# MindCore 会话迁移验收

## 需求和用例

| 编号 | 用户要求 | 测试及通过条件 |
| --- | --- | --- |
| M01 | 支持 Codex、Claude Code、OpenCode、DSH、Kimi Code、Antigravity CLI、Grok Build CLI 和 Gemini CLI 的迁入和迁出 | 对每一对不同存储格式执行两个方向的迁移，共 56 条。逐条比对消息角色、正文、顺序和压缩点。用目标原生客户端按新 ID 打开历史，追加一轮后确认同 ID 持久化并能再次读取。 |
| M02 | 同时支持相应的 CLI 和桌面，其他 Agent 都能迁入 Codex | 逐个验证 CLI 与桌面别名作为来源和目标。Codex 原生分页使用小页翻到末尾。共享存储的客户端分别验证入口和显示，同一物理会话的打开证据可以复用。 |
| M03 | Claude Desktop 个人 Chat 与其他 Agent 流转 | 用包含多会话的个人导出指定一个 ID，验证选出正文且未复制其他会话，共 13 个目标入口。验证个人 Chat 作为目标时给出明确错误或不可用状态。 |
| M04 | 长会话、压缩前后都能恢复，Kimi 压缩点原生呈现 | 长样本含 7 轮后压缩、压缩后再聊、带摘要及只有边界两类压缩点。查位置、顺序、正文和不存在重复的压缩摘要。Kimi 额外检查原生压缩事件及历史消息，界面中不出现代表压缩点的用户气泡。 |
| M05 | 加密思考、签名及加密压缩的 A → B → 原 A 往返 | 对 Codex 加密思考、Codex 加密压缩、Claude 签名思考分别留存原始记录。迁到 B 时核对原生私有字段没有被写到 B，向 B 追加一轮再返回原 ID，核对原字节仍在并观察 A 的原生续聊请求。变更原记录及起始前缀的负例必须失败。 |
| M06 | 保持源会话、稳定 ID 和原项目 | 测试按 ID 和按文件两种入口、同次迁移重复执行、工作区切换和没有工作区的文件。核对源数据原样保留、原生目标 ID 与回执一致、重复执行没有新增重复会话。 |
| M07 | GUI 里的迁入会话可继续对话 | Codex Desktop、Claude Desktop Code、OpenCode Desktop、DSH Desktop、Kimi Desktop 分别打开对应迁入 ID，检查最早和最近轮次、压缩点、追加回答后关闭重开。记录界面显示、原生读取和实际推理三项。 |
| M08 | 通过 MCP 调用外部 Agent，重连和唤起原会话 | 对 13 个已注册路由枚举真实执行方和调用方用例。另测失败、取消、失败唤起重试及同任务重复确认。 |
| M09 | 发布 README、Logo、实际验收记录和 session ID | README 可直接上手并描述客户端限制。Logo 可读。验收记录列出运行过的用例、失败或待测及会话 ID。若有无法解决的阻塞，推送私有并在 README 中说明。 |
| M10 | 更新桌面客户端并保持向后兼容 | 记录更新前后桌面和自带运行时版本。用新版读取旧版原生日志和旧迁移回执，确认旧 ID 仍能打开。续聊后再次读取并迁出，核对原历史只出现一次、原文件和私有记录保留、旧回执仍能用于回迁。 |

## 可枚举的方向

[无损迁移与往返测试设计](LOSSLESS-ACCEPTANCE.md)定义全量有向矩阵、每个方向的原生续聊和往返数据断言，以及现有覆盖情况。

可写入的 13 个客户端入口为 Codex CLI、Codex Desktop、Claude Code CLI、Claude Desktop Code、OpenCode CLI、OpenCode Desktop、DSH CLI、DSH Desktop、Kimi Code CLI、Kimi Desktop、Antigravity CLI、Grok Build CLI、Gemini CLI。另有 Claude Desktop 个人 Chat 导出入口。

14 个入口有 182 条不同入口的有向路线。其中 156 条连通两个可写入口，13 条从个人 Chat 迁出，13 条以个人 Chat 为目标且受阻。再加 13 条同入口复制，合计 182 条可执行的正向存储投影。跨存储入口去重后覆盖 56 个有向格式组合。原生应用打开、追加及重新读取见 M01 和 M07。

数据形态按实际契约枚举：

- 普通消息、中文及 Unicode、多段文本、连续同角色内容、带或不带尾部换行。
- 长对话中的单个和多个压缩点、可读摘要、只有压缩边界、压缩后新增轮次、无压缩。
- Codex 的签名或密文、Claude 的签名思考、Claude Code/Desktop 真实存储差异、DSH 的 Zstandard、Kimi 的新旧压缩记录、OpenCode 1.x 导出和 2.x 原生存储。
- 不支持转换成目标正文的工具状态、附件及子会话，检查源快照保留可恢复的原始记录。损坏的输入、错误 ID、会话占用、无源工作目录和目标缺失必要模型都要显示具体错误。
- 原 A 未变、后来追加、前缀冲突、无新增和重复回迁。原生客户端重新打开后确认历史和新消息都在。

## 记录证据

分别记录历史比对、原生客户端打开和模型续聊，附环境版本及可复查的源和目标 ID。桌面界面单独记录打开和重启后的结果。隔离测试使用合成内容。若客户端登录、模型响应或桌面入口不可用，按项记录已经过的检查及具体卡点。

### 运行持续验收矩阵

安装 Python 3.12 及 pytest。快速验收只用合成数据和隔离的任务库。原生存储验收额外需要 Codex CLI、OpenCode 2.x 和 `zstd`。使用 Node.js 并将 `MINDCORE_GEMINI_ENTRYPOINT` 设为已安装 Gemini CLI 的 `bundle/gemini.js`，可额外执行 Gemini 回环续聊。定时原生验收会安装并运行固定版本。

通过 Windows 后台任务运行时，可以用 `pythonw.exe` 启动同一入口并重定向标准输出和错误输出。MindCore 以无控制台方式启动自己管理的原生 CLI 子进程。

```powershell
python -m pip install pytest==8.4.2
python acceptance.py --list
python acceptance.py
python acceptance.py --profile native
python acceptance.py --profile native --source codex --target claude-code
python acceptance.py --profile native --require-complete
```

`--list` 生成完整用例清单。`--source` 和 `--target` 筛选方向，保留共享用例。`--output` 指定机器可读的 JSON 路径。默认保存在 `.mindcore/acceptance/`，包含稳定用例 ID、断言、执行方式、状态、版本与证据位置。原生断言还记录适用的合成会话 ID 和回执。所有报告使用本次运行的证据。

| 执行方式 | 当前可自动运行的检查 | 运行时机 |
| --- | --- | --- |
| `quick` | 旧快照兼容、原始记录与篡改检查、Kimi/Grok 压缩、MCP stdio 与任务路由、发布文件和矩阵契约 | GitHub Actions 在提交和 PR 运行，也随定时、手动任务运行 |
| `native` | 182 条合成正向存储投影、重复迁入和 Chat 导入拒绝。原 ID 回迁包含无增量、正文写回、OpenCode 入队、重复回迁和目标原始记录保留 | GitHub Actions 每周或手动触发。也可本地运行 |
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

2026-11-25 Windows 验证通过 182 个正向迁入和重复迁入用例，以及个人 Chat 目标拒绝检查。原 ID 回迁覆盖 64 个物理存储组合的无增量检查，49 个组合实际写回合成正文，另有 7 个组合用 OpenCode 原 ID 入队。后 56 个组合复测幂等和 B 端历史不变。7+1 轮样本包含中文、Unicode、一个可读压缩摘要和一个无摘要压缩点。个人 Chat 导出用例从多会话导出中选出指定 ID，并核对原始归档。

### 已验证的升级路径

| 客户端或格式 | 结果 |
| --- | --- |
| OpenCode Desktop 2.3.0 → 2.4.1 | 利用隔离的旧数据库，以原 ID 打开并通过本地模拟模型续聊。新一轮持久化，模型收到旧压缩摘要一次，更新后的会话成功迁到 Kimi Code。 |
| DeepSeek Harness Desktop 0.2.1-rc.5 → 0.2.3-alpha.2 | 新版自带 ACP 在旧会话的隔离副本中按原 ID 续聊，本地模拟模型应答持久化，原有的单个无摘要压缩点仍可读取。另用含摘要的样本核对了模型请求、MCP 重连和回迁。 |
| Codex 旧版迁移回执与快照 | 当前版本可验证旧投影，使用旧回执检查原会话增量，并识别混合版本快照间的新增历史。按新规则重新迁入时移除重复压缩摘要，旧 ID 与原始日志保留。 |
| Kimi Code 旧版压缩气泡 | 旧日志和回执仍可读取，重新迁移生成稳定的修复版 ID。修复版写入原生压缩事件，保留压缩前后的历史。原生 CLI 能载入。 |
| Kimi Desktop 1.4.2.0 → 1.4.3.0 | 正式签名的安装包覆盖安装成功。新版桌面打开旧迁入 ID `ses_fb53af650f9d53499717a80ca37fa609`，多轮历史可读。桌面提交新问题后报模型请求失败。原生压缩记录已在存储中验收，桌面没有独立压缩区块的通过证据，线上回答和重开后的持久化尚未通过。 |
| Kimi Code CLI 2.3.1 | 同一迁入会话的隔离副本以原 ID 接回环模型续聊，记录从 18 项增至 20 项，压缩点仍为一个。模型请求含压缩前后的已知事实，原会话日志保持原样。 |
| Codex Desktop 26.1117.4957.0 → 26.1120.5083.0（Windows 包版本） | Windows 已部署新包。旧进程运行期间延迟注册，新版桌面续聊及兼容验收须在重启完成后执行。 |
| Gemini CLI 0.71.1 | 原生 `--list-sessions` 和 `--resume` 打开迁入 ID `ebb15e6b-cc48-5e20-88f1-b58c808b72b5`。本地回环请求携带压缩摘要一次，回答写回同一 ID。随后将 Gemini 实际生成的两条消息回迁到隔离的原 Claude 会话 `3e0d87b5-7a13-5a39-8b0b-1d9dfcf7d4b4`。 |

### MCP 进程重连

自动化用例启动两个独立 stdio 进程并复用 SQLite 状态库，检查任务完成后收件、错误调用方与非终态确认拒绝、重复确认以及收件箱清空。路由列表覆盖 13 个入口。另用原生 Codex CLI 接回环模型，确认首个 MCP 进程断开后后台任务能继续，结果唤起并追加到调用方原会话，新 MCP 进程仍能读取该任务结果。此次回环验收的后台会话为 `01a20ec1-299f-7182-a0be-09b23a2c298f`，调用方为 `01a209ef-f1bc-73d1-8d62-5c95b9ec9f49`。

原生 Gemini CLI 0.71.1 的回环用例调用 `gemini --acp`。测试通过独立 MCP 进程派发、重连、收件和确认，复用原执行方 ID 续接任务，并按原调用方 ID 收到唤起。CI 使用同一用例。

### 长会话实测

以包含 7 轮对话、一个真实 Codex 压缩点及压缩后一轮对话的长会话为源。迁入 Antigravity CLI 和 Grok Build CLI 后，原生客户端均以迁入 ID 续聊，抽查的三个跨压缩点事实均匹配。旧历史和新增轮次保存后再迁入 Codex，两个目标都按页匹配 19 项记录。相同长会话在 Claude Code、OpenCode、DSH 和 Kimi 的本地副本也都成功再迁入 Codex，副本已有的新增历史一并计入。Kimi 的迁入和原生加载通过，其模型请求返回认证错误，尚无真实回答。

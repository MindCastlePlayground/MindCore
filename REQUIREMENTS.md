# MindSkiff 多 Agent 协作与会话流转需求

**需求与本机交付范围 · 2026-12-13（北京时间）**

日常开发时，你在当前对话里请其他 Agent 帮忙，主控负责拆任务、收结果、整合与验收。想换一个 Agent 继续整个任务时，再手动交接会话。两种场景都要求你能在接收方的桌面应用里找到对应项目和对话，打开后接着聊。

| 你说的话 | 接收方收到什么 | 之后谁继续 |
| --- | --- | --- |
| “请 DSH 查一下这个失败用例。” | 在对应项目新开会话，只收到任务、用例和指定材料 | 原主控收回结论，继续修复 |
| “让上次查这个问题的 DSH 接着查。” | 按会话 ID 续接上次的对话，沿用原有上下文 | 原主控收取这一次的答复 |
| “把补充发到我开着的那条对话。” | 指定窗口里的那条对话直接收到消息，沿用自己的工具、模型和审批环境 | 原主控只收与补充请求对应的答复 |
| “接下来改在 DSH 里做。” | DSH 接手原主控的历史、项目关联和可用资料 | 你在 DSH 继续。回去时可以把新增内容带回原对话，也可以连同原历史另存为新对话 |

**后台新建、按 ID 续接、向已开会话原位投递分别标注。桌面能否看见这条会话，另行验证。** 指定方式不可用时，说明原因、保留进度。禁止静默更换调用方式、会话、Agent、模型、计费渠道或主机。

**阅读导航**　[日常委派](#delegation) · [桌面与项目](#desktop) · [切换主控与回迁](#transfer) · [中控台与额度](#console) · [产品清单](#catalog) · [Cursor 与 Grok Build](#grok) · [流转与调用矩阵](#matrix) · [SSH 远程协作](#remote) · [已有证据](#evidence)

下文将产品目标、建议接入的范围和已验证能力分开记录。目标是覆盖多数常用开发 Agent，允许同一款产品既做主控也接收任务。本轮以本机实际安装的 CLI 和桌面入口为准，优先保证会话交接和回迁。第 6 节保留市场清单，第 8 节区分产品目标和本机矩阵，未安装的候选暂不扩展。第 9 节 SSH 只保留设计。

<a id="overview"></a>

## 1. 两类使用者，共用一套任务和会话记录

| 使用者 | 日常入口 | 能完成的事 |
| --- | --- | --- |
| 主控 Agent | 当前命令行（CLI）、桌面应用（Desktop）或开发环境（IDE）里的原生插件，必要时通过 MCP 工具接入 | **以委派为主**。查可用助手、派发、等待或接收回报、补充要求、停止任务。按需查询额度或准备交接 |
| 人 | MindSkiff 中控台应用 | 手动切换主控、选回迁方式、打开原生对话、看任务进度和完整委派树、处理待决事项、查历史、管理额度与预测用量 |

一个主控只需学会一套委派操作。无论谁发起，同一任务在主控、中控台和执行端都能相互定位。插件和中控台共用项目映射、权限、任务编号及结果，关闭中控台不应取消后台工作。

**系统边界**　MindSkiff 管理任务、会话去向、恢复资料和操作记录。Agent 宿主管理原生会话、工具与授权。模型提供方负责推理、计费和可用额度。更换推理来源不会自动获得另一款 Agent 的工具、历史或桌面能力。会话交接不自动合并代码、复制整个仓库、迁移登录态或恢复运行中的进程。

<a id="delegation"></a>

## 2. 日常开发以委派为主

### 2.1 一次委派怎样完成

1. **主控确定任务。** 借鉴 `agent-dispatch` 的用法，交代目标、必要背景、工作目录、可读写范围、验收条件和期望交付物。默认只传任务所需材料。指定了助手、模型、强度、账号或执行地点时，原样保留这些限制。
2. **选择接收方式。** 后台新建独立会话，按 ID 续接指定会话，或投递到指定的已开会话。续接可以启动独立运行进程，必须显示实际执行方式。遇到目标正忙，只有目标支持排队或补充指令时才能按所选方式处理，不能抢占当前轮次。
3. **接收方工作。** 主控拿到任务号、接收方会话 ID、项目、运行位置和收取结果的方式。中控台可按任务直接打开对应原生会话。若原生 ID 稍后生成，先返回任务号，再补齐关联。并行任务分别指定工作范围。共用目录的实际写入相互可见，重叠修改须协调或隔离。
4. **回报与验收。** 执行方返回结论、改动、验证证据、未完成项和阻塞原因。主控能直接打开详细记录，针对同一任务补充要求，或另派新任务。主控负责取舍和最终验收，单个助手声称完成不等于整项工作通过。

主控可以在已授权范围内自主委派。互不依赖的子任务可并行运行，按各自进度回报。一个任务等待审批时，其他任务可以继续。主控能判断哪些结果齐备，哪些依赖仍在等待。允许读取材料、写文件、再委派给第三方、扩大费用和让回报触发新一轮推理，分别受用户和宿主授权约束。子任务不得扩大父任务的权限。多轮讨论须保留发起人、收件人和停止条件，避免两个助手把彼此的回复当作新任务循环转发。普通对话、历史指令、工具日志和迟到的旧回复不得触发新委派。

### 2.2 有的主控能收通知，有的只能等

| 运行条件 | 主控看到的行为 | 异常时如何继续 |
| --- | --- | --- |
| 宿主能向原会话异步送达结果 | 派发后立即返回任务号，主控可以先做别的事。完成或需要决定时送回对应会话 | 原会话繁忙时按宿主规则排队。离线时保留未读结果，重连后按任务号补收 |
| 宿主只能等待当前调用返回 | 当前调用等待答复，长任务在允许的等待时间内返回进度或结果 | 等待到期保留原任务号，下次只继续等待。不得重新派发或占用第二份额度 |
| 执行端有事件流，主控没有唤醒能力 | 中控台可即时更新，主控在下一次查询或恢复时取回结果 | 显示“结果待领取”，不宣称主控已恢复工作 |
| 回传中断、消息重复或到达顺序打乱 | 以原主控会话、任务、请求轮次关联结果。同一结果只触发一次后续动作 | 只重试投递或确认。已发出但收件状态未知时先核对，不能盲目重发 |

**任务执行、桌面显示、结果回传各自记录状态。** 例如“执行已完成，桌面待验证，结果待主控领取”。提交、接收、执行中、等待授权、完成、失败与取消均能追溯。已收取结果和主控已继续工作也要分开。停止转发、请求执行方取消、执行方确认停止分别显示，已产生的文件改动和费用仍留在记录里。

<a id="desktop"></a>

## 3. 委派和流转都要能在对方桌面继续

### 3.1 怎样算桌面可用

- **找得到。** 在指定账号、主机和项目的原生历史中能定位到目标会话。必要时按授权注册项目或建立关联，复用已有登记。记录原生 ID、打开方式，以及是否需要刷新、重开或切换筛选条件。桌面未开时保留待核对状态，下一次启动后再确认。
- **看得全。** 打开后能查到开头、最新消息、任务来源、压缩位置及宿主允许显示的材料。分页遗漏、只看到标题或只有中控台副本时，指出缺口。
- **接得上。** 在桌面追问一条需要已有上下文才能回答的问题，关闭重开后仍能找到新增轮次。另用 CLI 按同一 ID 或明确的映射验证。若两个入口使用不同记录，展示实际关系和各自 ID。
- **投得准。** 只有指定的已开会话真正收到本次消息并给出关联回复，才算原位投递。另起 CLI、写入会话文件、服务返回入队成功都不足以证明这一点。

有配套桌面的产品必须验收上述前三项，原位投递另列。只有 CLI 的产品标为“无配套桌面”。用户指定兼容的第三方宿主时，须注明实际宿主和能力。要求原厂桌面可见却无法满足时，先显示限制，由调用方决定是否接受仅后台执行。

### 3.2 同一个项目可以有多个目录

以 Codex 项目同时包含 `app`、`lib` 两个目录，接收方 DSH 只能登记一个主目录为例。任务是检查 `app` 中的失败用例，测试引用了 `lib`。

| 环节 | 预期处理 |
| --- | --- |
| 确认项目 | 同时记录源项目、全部根目录、当前工作目录、仓库与工作树、主机和用户配置。项目重名、不同分支或同名目录不能互相替代 |
| 登记到 DSH | 有明确工作目录时以 `app` 为主，复用或注册到正确项目。能授权附加目录时仅加入所需的 `lib` 范围。无法挂接时列出受影响的依赖，允许明确拆分任务或另选映射 |
| 权限与归属 | 不把共同父目录自动当成项目，不扩大读写范围。保留原发言者、实际执行者和工具来源，避免把派单摘要写成用户亲自说过的话 |
| 返回 Codex | 恢复原多目录关系、活动目录与会话归属。重复交接不重复注册。目标目录已移动、缺失或对应多个工作树时保留候选，由用户消除歧义 |

这种映射同时适用于单目录到多目录、Windows 与 Linux 路径互换、同机多个用户配置，以及本地与 SSH 项目并存。应用升级后按目标版本实际能力重新判断。

<a id="transfer"></a>

## 4. 手动切换主控与无感回迁

一次交接以你选定的时间点为准，不要求实时同步。假设你从 Codex 切到 Claude，随后又回到 Codex。你不必自己找原始文件、重建压缩记录或复制粘贴历史。

### 4.1 交出去时

1. 选源会话和目标项目。提前说明将带走哪些内容，哪些只能原样留存，哪些材料缺失，以及对方能否在桌面和 CLI 继续。源会话正在写入时选稳定的交接点，不截取半轮工具调用。
2. 保存源端原生记录和关联资料，建立交接回执，记录原 ID、版本、根目录映射、历史边界、目标 ID 和可核对的内容摘要。保留源会话，跨产品迁入新会话，不覆盖对方无关的已有对话。
3. 如果两端确实共用同一原生会话，可直接切换入口。需要独立历史时创建副本。仅以摘要或引用交给对方时明确标为“材料交接”，不得计作完整流转。
4. 在目标端查看历史并续聊。主控归属随此次交接更新。原主控尚未结束的委派继续保留原任务号和回报去向，交接时可明确移交后续收件权。已经送达的结果不得再次触发。

**接手时只选一次会话。** 完成迁移后，用户可以直接选择该次迁移记录和执行端，在接收方继续上一轮。后台自动使用回执中的项目、会话库和原生 ID 或历史文件。即使当前终端打开的是另一个项目，也应接续刚刚迁入的会话。后续按任务号继续时仍绑定同一记录。接手后的提问和回迁的问答保留用户原话，避免把子任务的委派限制带给新主控。来源只读时，接收方仍可以续聊，界面应明确标出无法写回来源。

提交前核对来源快照、接收端原生记录和迁入时的历史前缀。若目标目录、绑定项目、会话身份或已迁入的正文发生冲突，告知用户具体原因并停止。正常追加的新问答可以保留。旧回执沿用生成时的历史规则，缺少必要信息时保留原有按 ID 续接途径。后台接手、在桌面打开、原位投递分别验收。

### 4.2 哪些内容必须保住

| 内容 | 在接收端工作时 | 回到来源端时 |
| --- | --- | --- |
| 消息、系统事件、作者、顺序、时间、模型及扩展字段 | 用目标端支持的角色和事件表达，保留原标识对应关系 | 还原来源端既有格式和归属，追加的内容可区分实际来源 |
| 上下文压缩 | 保留压缩前后关系、原摘要、无摘要的压缩点和多次压缩顺序。长历史按目标端容量装载，可追查未进入当前上下文的原文 | 保留原压缩记录和旧版格式，新增压缩点只出现一次。不得把压缩事件模拟为用户发言 |
| 加密压缩、加密思考、签名思考和未知二进制字段 | 按来源端原始字节、顺序、关联 ID 和必要上下文保管。目标无法解释时只使用可合法读取的内容 | 自动恢复原始密文与签名，由原生客户端读取。不得解密重写、伪造签名或把另一端的签名套到新增内容上 |
| 工具调用及结果、附件、图片、检查点、分支和子会话 | 保持输入输出配对和资产引用，列出缺失或无权访问的依赖。历史操作不重新执行 | 复核原文件和引用关系，新资产可定位。接收方专有记录也须保留可回到该端的原件 |

每类资料分别回答三件事，**原件能否恢复、界面能否查看、下一轮能否使用**。只有备份时标明“仅可恢复”。若加密数据绑定原账号、设备或会话 ID，必须在迁前说明新 ID 的限制。原件仍需保存，只有在指定位置由原客户端成功读取后才可标为无感还原。

### 4.3 回来时明确选择去向

| 用户选择 | 假设出发前有 20 轮，接收方新增 3 轮 | 必须保留 |
| --- | --- | --- |
| **回原会话** | 在原 ID 上只接入新增 3 轮。无其他变更时原会话共 23 轮 | 原有 20 轮的原生记录、压缩、签名及私有字段不被反向转换覆盖 |
| **回新会话** | 从出发时的原生记录建立新 ID，再接入这 3 轮。新会话共 23 轮，原会话仍为 20 轮 | 原 ID 和接收方 ID 不变。记录新分支来源、必要的 ID 映射及原生客户端对受保护字段的验证结果 |

- 回迁按交接回执比对基线，只带回尚未应用的增量。无增量不写，同一次回迁重试不重复追加或重复建分支。连续多次往返须能追溯每段新增内容属于哪次交接。
- 两边都继续过、压缩重写覆盖了分界点、源 ID 不符或增量顺序不明时，保留两边，指出从哪里分叉。可另存新分支，不猜合并顺序。仅支持入队的产品分别记录已排队、已消费和重开后可读。
- 旧 CLI 参数、旧 ID、快照、已迁入会话和回执继续可用。旧回执按生成当时的规则核对历史，新迁移使用当前规则。格式升级同时验旧记录读取、重开、续聊后再次读取。修复旧导入时保留原件。

**同一交接分两次回迁。** 假设原有 20 轮，接手端先完成 2 轮并回迁，随后又完成 1 轮。第二次选择原会话时核对已回的 2 轮，只追加第 3 轮。再次执行仍是 23 轮。选择新会话时，用出发时的 20 轮和接手端累计的 3 轮建立分支。原端有独立新发言、接手端改写已回内容或记录顺序无法核实时，停止向原端追加。按原 ID 入队的入口要验证两批消息的顺序、实际消费和重试结果。

### 4.4 压缩发生在哪里，谁承担费用

| 选择 | 执行时间与额度 | 继续工作时能看到什么 |
| --- | --- | --- |
| 不压缩（默认） | 不请求摘要模型。指定预算后，超出预算就停止 | 按目标格式导入完整可迁移内容 |
| 迁移前压缩 | 本端先生成摘要，消耗本端账号额度，再交给对端 | 摘要及预算内的最近原文 |
| 迁移后压缩 | 对端接收材料后先暂存，由对端模型生成摘要，消耗对端账号额度 | 同上。正式会话在预算检查通过后才创建 |

只对可以交接的正文和可读压缩段生成摘要。原生记录、签名和密文留在原端快照。选择 OpenCode Go 时单独指定摘要模型，使用 Go 额度。摘要模型与续聊模型分别记录，任何失败都不得静默切换。`matrix --local --json` 的 `compact_before` 和 `compact_after` 列出各端可用的计费渠道。`compact_before_conditions` 和 `compact_after_conditions` 标出各渠道必填的摘要参数。WorkBuddy 和 ZCode 的原生摘要需要对应端的独立配置目录及已启用的模型，ZCode 使用 `provider/model` 格式。Antigravity Desktop 可明确选择 `agy-acp`，使用本机 agy 登录账号在隔离库中生成摘要，或选择 OpenCode Go。回执分别标明压缩端、执行程序和实际渠道。Aider、Void、Grok App、Grok Build IDE、Agents Window 和三个只读来源没有独立的原生摘要通道。在这些来源压缩须显式选择 Go。目标还须支持接收摘要。Grok Build IDE 和 Agents Window 允许用一条开头摘要接手，其后只保留完整问答。接收后压缩须显式选择 Go。计费前要检查独立配置已关闭，IDE 还须唯一匹配已登记的项目。TRAE 手动文件支持开头摘要和完整问答。迁前按来源选择压缩渠道，迁后须显式选择 Go。生成文件前须预留摘要标记和输出空间，回迁时核对标记与摘要，避免将摘要写回来源。回迁按实际导入的前缀核对，只追加接手后的新增内容。

**避免对端无法自救。** 一次塞入全部原文可能使模型连“请压缩”这条指令也无法受理。接收区只接收数据，每一块交给独立的短请求处理。计算时分别考虑目标窗口与摘要模型窗口，为系统指令、工具、摘要输出和下一轮续聊留空。单条消息过长也须分块，保留字符边界。多份摘要仍过长就继续分批合并。摘要无效、合并没有缩短、服务拒绝或预算不够时，保留原件和已完成的分块，停止创建目标会话。

摘要请求和正式续聊分别核算。CLI 用 `--reserve-tokens` 给目标会话预留空间，用 `--compact-reserve-tokens` 单独预留摘要端的系统和工具开销。后者省略时沿用前者，摘要输出另扣。回执分别列出单次摘要输入上限、正式会话历史上限及实际导入材料的估算值。摘要中断时，CLI 显示本次计费渠道、已报告的用量、缺少用量的请求和复用次数。未返回用量时保留未知状态。

目标端额外写入的说明和压缩标记也占用预算。客户端返回实际用量后，应核对系统与工具开销是否使摘要超窗。发现超窗时立即停止继续请求和正式写入，说明已经产生的用量。调整窗口后，仅复用来源、处理端、模型、输出上限和具体请求均匹配的有效摘要。

需要核对公开项目名称、工单号等关键原文时，CLI 可重复指定 `--compact-require`。先在可交接内容中核对，缺项时不调用模型。摘要和保留的近文合并后再次检查，缺失任一项都停止写入目标。使用缓存也要检查。此项只验证指定文字是否保留，事实和语义仍需在续聊时确认。

以目标窗口 16,384、预留 4,096 为例，历史最多使用 12,288 的预算。用超过窗口的单条消息验证摘要和再次续聊，要求能答出迁前随机口令，返回原会话后原有记录完整，重复执行不会再次追加。原生输入包装和分词因模型不同而变化，回执区分预算估算和提供方实报用量。

<a id="console"></a>

## 5. 人类中控台

手动切换主控时，用户能选择压缩时机、推理渠道和摘要模型。展开「上下文预算」可分别查看接收方能容纳多少历史、摘要模型每批能读多少材料，并调整各自预留、摘要输出上限及近文条数。核对文字每行一项，失败时指出缺项序号和发生阶段。回执分开显示估算空间、实际调用次数、缓存复用和提供方报告的用量。用量不完整时标注已知部分或未知。

回迁时列出原会话与新分支的可用选项。只能带回正文及可读压缩段时，先说明限制并由用户选择。新分支创建后给出可再次定位的会话 ID 或历史文件标识，审计记录保留去向。

### 5.1 从一个主控会话看到整棵委派树

例如主控把复现交给 DSH，把审查交给 Claude。Claude 在许可范围内又请 Kimi 核对文档。中控台从这条主控会话出发，还原下列关系。

```text
Codex 主控会话
├─ DSH 复现失败用例        已完成，主控已收取
└─ Claude 审查修复         等待下级结果
   └─ Kimi 核对接口文档    已完成，结果待 Claude 领取
```

- 根节点对应主控会话，下面每个节点对应一项委派。同一会话可接多项任务，一项任务可有多轮补充或重试。每个节点保留根会话、直接上级、发起与执行会话、主机、项目、起止时间、权限、状态、结果及可归属的用量。重试记录在原任务下，不虚增新子任务。
- 可按项目、主控会话、时间、执行方和状态查询，逐层展开并打开原生会话。手动流转、分支、回迁是会话关系，另行关联。切换主控后仍能沿最初的根追到所有后代、失败分支和迟到结果。
- 历史审计能还原谁在何时把哪些范围交给谁、由谁授权、哪些内容实际送达、何处执行、如何结束以及结果送到哪里。记录变更前后的去向和原因。原生子任务不可见时标出不可观测部分，不能把未知显示成零项。
- 凭据不进入提示词、回执、审计或导出。默认展示必要摘要和证据引用，正文、资产与原生归档分别控制访问。清理 MindSkiff 记录不连带删除原生会话。

### 5.2 全 Agent 额度查看、管理与预测

覆盖清单中的每个入口，包括未登录、无查询接口及仅能手动填报的产品。参考 BURNLINE 的功能记录中对订阅、重置倒计时、账号连接、来源探测和自定义数据源的处理，界面独立设计。

| 需求 | 用户应能看到或操作 |
| --- | --- |
| 看总量 | 按提供方、账号、套餐、模型和计费周期看已用、剩余、重置时间、最后更新和来源。CLI、Desktop 及多个 Agent 共享额度时只合计一次。并列展示短时、每周等同时生效的限制 |
| 管理 | 连接或断开官方授权，刷新、修正账户与共享额度的对应关系，为缺少接口的渠道录入上限和实际读数，设置提醒和预算。区分官方值、用户填报、按任务估算、过期、查询失败和未知 |
| 看进度 | 固定周期预期已用比例 = 已过时长 ÷ 周期总时长，限制在 0%～100%。显示实际已用与预期相差多少**个百分点**，剩余时间、建议日均可用量和预计耗尽时间 |
| 做预测 | 标明采样区间和算法。滚动窗口按用量逐笔释放或依据官方重置数据估计，按量付费按余额与消耗速度估计。无上限、样本不足、零消耗、刚重置或读数过期时不编造耗尽日期 |
| 辅助决策 | 查出高消耗的任务和共享池，提示哪些授权渠道还可用。不能精确分摊到任务时保留未归属用量。提醒、建议和实际切换分开处理，不自动改模型或动用另一账号 |

**示例**　7 天固定周期还剩整 4 天，已过 3 天，按匀速应使用 3 ÷ 7 ≈ **42.86%**。若实际用了 **55%**，快了 **12.14 个百分点**。余下 45% 要用 4 天，平均每天可用总额的 **11.25%**。若保持前三天的速度，每天消耗总额约 18.33%，约 **2.45 天**后耗尽，比重置早约 1.55 天。以真实重置时间计算，天数仅用于展示。

[OpenCode Go](https://opencode.ai/docs/console/harnesses) 可列为兼容执行端的可选推理来源。选择前列出模型、数据去向和计费池，仅向对应服务提供其凭据，不改日常客户端配置。一次通过 Go 的调用只计入实际渠道，不能据此认定原厂订阅有余额。

<a id="catalog"></a>

## 6. 产品清单与逐项接入建议

### 6.1 统计口径和统一入口

截至 **2026-12-13**，按原厂文档、版本公告、开源项目、[ACP 目录](https://zed.dev/acp)及本机安装记录交叉整理。重点覆盖能在项目中使用工具、执行任务并保留会话的 CLI、独立桌面应用和 IDE 内的 Agent。纯模型 API、仅网页聊天、只有补全能力的扩展不单列。公开目录持续变化，尚无可证明覆盖全市场的分母。

**建议主清单含 25 个产品或产品系列、50 个逻辑入口，分为 23 个 CLI 和 27 个桌面入口。** 保留 MindSkiff 现有入口，补入本机常用桌面和有广泛开发场景、第一方接入路径的产品。主流划分是本稿的选型建议，未按市场份额排名。第 6.4 节的候选需另行决定，未计入 50 个入口。

- **让主控发起请求。** 优先采用宿主正式开放的插件机制，由 MindSkiff 提供插件。其次用原生支持的 MCP（让助手调用外部工具的协议）。只提供脚本入口的产品再考虑受支持的命令。社区适配器仅作线索，不作为正式依赖。
- **让对方执行。** 按产品选择能保留会话 ID、项目、事件和审批的原生服务或开发包（SDK），也可用 ACP（客户端驱动 Agent 会话的协议）或官方非交互命令。能给宿主加工具，不代表能从外面操控宿主。宿主能加载 ACP Agent，也不代表宿主自己的聊天可以被读取。
- **控制上下文占用。** 默认只呈现“委派”和“查收或等待”两类常用动作。助手、模式、项目与主机作为参数。按需展开可选能力、续接、补充、取消和授权处理，不为每款产品复制一套工具。大段日志、完整矩阵、额度明细和归档正文留到明确查询时返回。保留旧接口兼容性。
- **核对本机。** 检查 Windows 命令解析、安装登记、应用包、实际程序及常见扩展目录。下文“未检出”只覆盖这些位置，未排查所有便携版、WSL、容器或远程主机。安装、认证、可执行真实推理、桌面可见分别取证。

### 6.2 现有八个系列及新增的三个桌面入口

下表沿用现有 8 个 CLI 和 5 个桌面标识。新增 Antigravity App、Grok Build IDE 与 Grok Build Agents Window。两个 Grok 桌面入口来自同一应用，历史和接收方式须分别检查。

| 产品与入口 | 本机依据 | 发起委派的推荐方式 | 作为执行方及桌面关联 |
| --- | --- | --- | --- |
| Codex · `codex` / `codex-desktop` | CLI 已找到，桌面包有 26.1209.2770.0 登记 | [原生插件](https://learn.chatgpt.com/docs/plugins) | 优先 [App Server](https://learn.chatgpt.com/docs/app-server) 的 `thread/start`、`thread/resume`、`turn/start` 与事件。区分另起服务与目标桌面实际连接的服务，核对项目及线程 |
| Claude Code · `claude-code` / `claude-desktop` | CLI 已找到，Claude 包登记 6.28899.6.0 | [Claude Code 插件](https://code.claude.com/docs/en/plugins) | [Agent SDK](https://platform.claude.com/docs/en/agent-sdk/sessions) 持久会话、按 ID 续接及分支。单验 [Desktop Code](https://code.claude.com/docs/en/desktop) 的项目索引与接收能力。Chat 和 Cowork 不套用 Code 的结论 |
| OpenCode · `opencode` / `opencode-desktop` | CLI 已找到，桌面 2.4.2 | [服务插件](https://opencode.ai/docs/build/plugins/server/)与[桌面插件](https://opencode.ai/docs/build/plugins/gui/) | 优先[目标服务 API](https://opencode.ai/docs/build/api)，按会话发消息、等执行事件、取当轮结果。确认桌面连接同一服务和工作区。入队不等于回答 |
| DeepSeek Harness · `dsh` / `dsh-desktop` | 发现随桌面分发的命令，桌面 0.2.3-alpha.2 | [官方扩展机制](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/cookbook/extension-cookbook.md) | 优先 [DSH SDK](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/sdk/client/README.md)，保留 ACP 运行路径，区分宿主内置与独立运行时。单目录项目按第 3 节处理 |
| Kimi Code · `kimi-code` / `kimi-desktop` | CLI 已找到，桌面 1.4.3 | [原生插件](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/plugins.html) | 用 [Kimi ACP](https://www.kimi.com/code/docs/en/kimi-code-cli/reference/kimi-acp) 驱动，核对[共享会话目录](https://www.kimi.com/code/docs/en/kimi-code-desktop/settings-and-extensions.html)及[主目录和关联目录](https://www.kimi.com/code/docs/en/kimi-code-desktop/project-and-session-management.html)。另验向已开对话直接发送 |
| Antigravity · `agy` / App | CLI 安装目录标注 1.1.22，运行时报告 1.5.10，App 2.40.0 | [原生插件](https://antigravity.google/docs/features/?tab=cli) | 用 [`agy acp`](https://antigravity.google/docs/cli/acp/) 驱动，核对会话加载能力和[会话所属项目](https://antigravity.google/docs/cli/conversations/)。App 的本地与每个 SSH 窗口分别定位 |
| Grok Build · `grok` / IDE / Agents Window | CLI 1.0.92，桌面 3.33.23 | [官方插件](https://docs.grok.com/build/agents-window/plugins)，各运行环境单独确认生效 | 终端走 ACP，程序控制的任务评估官方 SDK，IDE 旧聊天与新窗口分别验证。详见第 7 节 |
| Gemini CLI · `gemini-cli` | 本机未解析到命令。另有 Gemini 1.27.4 桌面登记 | 旧版扩展或 MCP，按版本和授权保留 | 沿用 ACP 和旧格式读取。Google 已[调整个人账号服务](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals)，企业或 API 渠道另核。独立 Gemini 应用不算该 CLI 的桌面入口，不自动换成 agy |

### 6.3 建议追加的 17 个系列

本表每个具名入口单独参与矩阵。IDE 中的开发助手和独立桌面同属桌面入口。插件只是接入手段，不重复计数。受版本、发行地区和操作系统限制的路径，保留条件并单验。

| 产品和纳入的入口 | 本机对照 | 主控入口与被调用路径 | 最先核对的会话边界 |
| --- | --- | --- | --- |
| GitHub Copilot · CLI / Copilot App / VS Code | VS Code 1.141.0 已装，独立 CLI 和 App 未检出 | [原生插件](https://code.visualstudio.com/docs/agent-customization/agent-plugins)或 MCP 发起，[Copilot SDK](https://docs.github.com/en/copilot/how-tos/copilot-sdk/setup/local-cli) 创建及[恢复会话](https://github.com/github/docs/blob/main/content/copilot/how-tos/copilot-sdk/features/session-persistence.md) | [App](https://docs.github.com/en/copilot/how-tos/github-copilot-app/agent-sessions) 与 [VS Code](https://code.visualstudio.com/docs/agents/run/sessions/manage-sessions) 分验本地仓库、工作树、WSL 和支持在终端恢复的会话类型 |
| Devin · CLI / Desktop（原 Windsurf） | 未检出 | Desktop 评估 MCP，[CLI 用 ACP](https://devin.ai/cli) | [旧 Windsurf 已更名](https://devin.ai/desktop)，检查 Cascade 旧历史和新桌面项目。云端任务单列 |
| Kiro · CLI / IDE | 未检出 | [MCP](https://kiro.dev/mcp/) 发起，[`kiro-cli acp`](https://kiro.dev/docs/cli/acp/) 执行 | 区分 CLI 版本、引擎和 IDE 原生会话，验证同项目下的列表与恢复 |
| JetBrains Junie · CLI / IDE | 有 IntelliJ IDEA，未确认 Junie 可用 | IDE 原生扩展，执行走 [Junie ACP](https://junie.jetbrains.com/docs/junie-cli-acp.html) | [IDE 托管的 ACP 聊天](https://www.jetbrains.com/help/ai-assistant/acp.html)与内置 Junie 记录分开，核对 IDE 项目和授权 |
| TRAE · TraeCode CLI / IDE 模式 / SOLO 模式 | Trae 3.5.28 已装，未检出独立 CLI | 按发行版用插件或 MCP，国内版有 [ACP](https://docs.trae.cn/cli_agent-client-protocol) 和[指定会话恢复](https://docs.trae.cn/cli_command-line-parameters) | [两种桌面模式](https://docs.trae.cn/ide_changelog)分别查历史与导出。本机发行版须单验，不能套用另一区域版本 |
| WorkBuddy Code（CodeBuddy）· CLI / [IDE](https://www.workbuddy.ai/docs/ide/) | 有扩展目录痕迹，未确认完整安装 | [IDE MCP](https://www.codebuddy.cn/docs/ide/User-guide/MCP) 发起，[CLI ACP](https://www.codebuddy.cn/docs/cli/acp) 或[非交互命令](https://www.codebuddy.cn/docs/cli/reference)执行 | 旧名称、国内外分发版和工作目录分别核对。勿把同名办公助手当作编程会话 |
| Qoder · CLI / IDE | 未检出 | [原生 MCP](https://docs.qoder.com/user-guide/chat/model-context-protocol)，执行走 [ACP](https://docs.qoder.com/cli/acp) | [CLI 可导出和恢复](https://docs.qoder.com/cli/commands)，另验 IDE 能否打开对应 ID。核对 Qoder CN 与通义灵码旧记录 |
| Qwen Code · CLI / [Desktop](https://qwenlm.github.io/qwen-code-docs/en/blog/quickstart/web-shell-and-desktop/) | 未检出 | 原生扩展或 MCP，优先验证自带 ACP，对比[实验性 SDK](https://github.com/QwenLM/qwen-code/blob/main/packages/sdk-typescript/README.md) | [桌面版本独立发布](https://github.com/QwenLM/qwen-code/releases)，核对内置引擎、项目索引和 CLI 的记录格式 |
| ZCode · CLI / Desktop | 已安装 3.14.5，内置 0.16.9。另验 4.2.0 独立副本，内置 0.18.4。独立 CLI 未检出 | [桌面 MCP](https://zcode.z.ai/cn/docs/mcp-services)，[CLI](https://github.com/zai-org/ZCode/blob/main/apps/zcode-cli/README.md) 按已发行版本核验服务模式与非交互调用 | 区分 ZCode 自身会话和它托管的其他 Agent。源码中可用的命令须与发行版对照 |
| MiniMax Code · CLI / Desktop | 未检出 | 按[官方项目](https://github.com/MiniMax-AI/minimax-code)采用 SDK 或 ACP，发起侧按版本用 MCP | [CLI 本地运行时](https://github.com/MiniMax-AI/minimax-code/blob/main/docs/architecture.md)不启动 DesktopService。两端是否能看到同一条历史仍须实测 |
| Cline · CLI / Desktop | 未检出 | 原生扩展或 MCP，评估 [`@cline/sdk` 与 CLI](https://github.com/cline/cline/blob/main/docs/getting-started/installing-cline.mdx) | [任务历史](https://docs.cline.bot/core-workflows/task-management)按产品入口核对，桌面模型渠道、任务目录和 IDE 扩展数据不可混用 |
| Kilo Code · CLI / Desktop | 未检出 | [`kilo serve` 或 `kilo acp`](https://kilo.ai/docs/code-with-ai/platforms/cli)，发起侧用 MCP | [桌面启动本地 CLI](https://kilo.ai/docs/desktop/overview)，先核对服务实例与原生 ID。分享副本不能计作原位续接 |
| Mistral Vibe Code · CLI / Desktop | 未检出 | 用[原生 ACP](https://docs.mistral.ai/vibe/code/use-vibe-in-other-ides)或官方脚本，发起侧评估 MCP | [桌面可管理本地和云任务](https://docs.mistral.ai/vibe/code/choose-cli-vscode-web-sessions)，分别核对运行位置、资料传输与续接 |
| OpenClaw · CLI / macOS 配套应用 | 未检出，本机 Windows 不验 macOS 应用 | 用原生工具和 [Gateway 会话选择](https://docs.openclaw.ai/cli/agent) | [配套应用](https://docs.openclaw.ai/mac/webchat)连接的网关、Agent、会话键和消息通道必须匹配。默认不向外部聊天渠道发送 |
| Hermes Agent · CLI / Desktop | 未检出 | 发起端用原生技能或 MCP，执行端核对 [ACP](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/acp.md) | [桌面应用](https://hermes-agent.nousresearch.com/)与命令行按配置、会话、记忆分别验证。共享记忆不代表共享对话 |
| WorkBuddy · 办公桌面 | 5.4.4 已装 | [官方插件](https://www.codebuddy.cn/docs/workbuddy/Plugins)可作为委派入口 | [官方 Open API](https://open.workbuddy.cn/en/docs/openapi) 支持查询在线状态、向本机助手发消息和按 `message_id` 增量读取。依赖 OAuth，接口经厂商服务，未提供指定桌面会话 ID 的契约 |
| Grok Bot · 桌面 | 0.71.2 已装 | 评估[官方插件和 MCP](https://docs.grok.com/grok-bot/mcp)发起 | 独立验证接收方式、执行授权与桌面记录，不复用 Grok Build 的任务或 ID |

### 6.4 次主流、专用和其他待选产品

下列产品有可查入口，是否纳入由用户决定。候选优先级依据是与日常委派的匹配程度、能否保留原生会话、是否有合适的桌面接收方。除特别注明外，未确认本机已有可用运行环境。

| 候选 | 可优先利用的入口 | 决策时需要考虑 |
| --- | --- | --- |
| [Aider](https://aider.chat/docs/scripting.html) | 本机有 `aider.exe`。官方单次消息或消息文件 | 已用 Go 实测按历史文件恢复，缺少原生会话 ID 与对应桌面入口 |
| [Factory Droid](https://docs.factory.com/sdk/typescript) / Factory App | SDK 本地服务、持久会话、事件流 | 先确认组织的[云同步设置](https://docs.factory.com/droid-cli/settings)，避免为桌面展示引入额外外传 |
| [Amp](https://ampcode.com/docs/sdk) | SDK 和[指定线程继续](https://ampcode.com/docs/threads) | 区分本地、远端运行和桌面可见范围 |
| [Goose](https://goose-docs.ai/docs/guides/goose-cli-commands/) | CLI 会话 ID、恢复及桌面 | 区分自身会话和[作为 ACP 宿主时的限制](https://goose-docs.ai/docs/guides/acp-providers/) |
| [Pi](https://docs.pi.dev/latest/rpc) | SDK 或 RPC 事件 | 适合嵌入。明确是否接受外部桌面宿主 |
| [OpenHands](https://github.com/OpenHands/OpenHands/blob/main/README.md) | Agent Server、SDK、CLI 和 Agent Canvas | 确认浏览器工作区能否作为单独产品形态，不能记作原生桌面 |
| [Warp](https://docs.warp.dev/agents/cli/quickstart/) | Agent CLI、恢复凭据及终端桌面 | 桌面与 CLI 分开安装，云端任务另核。恢复凭据按秘密处理 |
| [Zed](https://zed.dev/docs/ai/agents) / [JetBrains Air](https://junie.jetbrains.com/docs/junie-cli-acp.html) | 原生扩展或 MCP 发起，ACP 托管外部 Agent | 分别决定接入宿主自己的 Agent，还是只用作其他 CLI 的可视入口 |
| [Augment Auggie](https://github.com/augmentcode/auggie) | `auggie --print` | 先验独立任务，另查 IDE 记录与 CLI 的关联 |
| [Continue](https://docs.continue.dev/cli/headless-mode) | `cn -p` 非交互模式 | 可查一次性结果，持久会话与 IDE 续接需另外确认 |
| [Crush](https://github.com/charmbracelet/crush) | 评估命令行自动化与 MCP | 确认稳定的非交互输出和会话定位能力 |
| [GitLab Duo](https://docs.gitlab.com/user/gitlab_duo_cli/use/) | `duo acp` 或非交互命令 | 受实例、组织权限和项目身份约束 |
| [Atlassian Rovo Dev](https://support.atlassian.com/rovo/docs/rovo-dev-cli-commands/) | `acli rovodev run`、指定 ID 恢复 | 需绑定工作区，不能混用不同企业站点 |
| [IBM Bob](https://bob.ibm.com/docs/shell/getting-started/start-bobshell-non-interactive) | Bob Shell 非交互任务 | IDE 任务可见性、授权与组织数据边界待核 |
| [Snowflake Cortex Code](https://docs.snowflake.com/en/en/user-guide/cortex-code/cortex-code-acp) | CLI 的 ACP 服务 | 主要面向数据工作负载，数据库权限与代码仓权限分开 |
| [Docker Agent](https://docs.docker.com/ai/docker-agent/features/acp/) | ACP 与容器工作区 | 容器销毁后能否保留 ID、文件与会话 |
| [华为云码道 CodeArts](https://support.huaweicloud.com/intl/zh-cn/usermanual-cli/codeartsagent_cli_0034.html) | `codearts run`、会话管理与 MCP | 需查 IDE 与 CLI 的工程归属 |
| [百度 Comate](https://cloud.baidu.com/doc/COMATE/index.html) | 按开放的 IDE 扩展能力评估发起端 | 外部创建、续接和导出证据待补 |
| [QwenPaw](https://github.com/agentscope-ai/QwenPaw) | 本地助手和控制台 | 核对渠道隔离，勿与 Qwen Code 合并 |
| [AionUi](https://github.com/iOfficeAI/AionUi/wiki/ACP-Setup) / [DeepChat](https://github.com/ThinkInAIXYZ/deepchat) | 作为多 Agent 桌面宿主评估 ACP | 分辨宿主保存的对话和被托管 Agent 的原生历史 |
| [Cherry Studio](https://github.com/CherryHQ/cherry-studio/releases) | 评估本地 ACP Agent、子会话和压缩摘要展示 | 可作补充宿主，仍要验证能否往返原生桌面 |
| [ChatGPT Work](https://learn.chatgpt.com/docs/plugins) / [Claude Cowork](https://support.claude.com/en/articles/14128542-let-claude-use-your-computer-in-cowork) | 按各自宿主评估插件、任务入口与授权 | 分别核对工作会话、代码会话和具体执行环境，不继承 Codex 或 Claude Code 的接收结论 |
| [Gemini for Windows](https://blog.google/innovation-and-ai/products/gemini-app/gemini-app-now-on-windows/) | 本机有桌面应用，先核对可开放的外部工具和任务入口 | 没有证据表明它能直接恢复 Gemini CLI 的项目会话 |

**历史兼容和继续发现。** 本机还发现 Void，原项目说明[开发暂停](https://github.com/voideditor/void)。[Roo Code](https://github.com/RooCodeInc/Roo-Code-Docs/blob/main/docs/sunset.md)和 [iFlow CLI](https://github.com/iflow-ai/iflow-cli/commits)有停服公告，优先考虑旧记录读取。[通义灵码旧入口](https://help.aliyun.com/zh/lingma/agent)先与 Qoder CN 核实对应关系。Windows 应用登记中还会出现浏览器应用快捷方式，盘点时按图标路径区分，避免把 Grok 网页快捷方式的版本记在 Grok App 上。账号登录记录、原生对话记录和跨端可续接关系也须分别判断。

[ACP 注册目录](https://github.com/agentclientprotocol/registry)还包含或可用于追查 AgentPool、Autohand Code、Blackbox AI、DeepAgents、fast-agent、Poolside、Stakpak、VT Code 等长尾实现。进入候选表前逐项核实官方发行方、维护状态、接口方向和实际宿主。新增版本保留旧名称和旧记录的识别规则，避免因更名重复登记。

<a id="grok"></a>

## 7. Cursor 更名为 Grok Build 后，怎样处理既有会话

**产品目录合并，终端、IDE 和 Agents Window 分别验收。** [2026-11-30 官方公告](https://grok.com/news/cursor-is-now-grok-build)说明 Cursor 成为 Grok Build 桌面应用，终端沿用 Grok 的交互方式并引入 Cursor 的 Agent 运行能力。[安装说明](https://docs.grok.com/build/agents-window/help/getting-started/install)仍区分桌面与终端。[新版 CLI 说明](https://docs.grok.com/build/whats-new)也区分旧 Grok CLI 和旧 Cursor Agent 的更新路径。

### 7.1 本机能确认什么

| 本机证据 | 对 MindSkiff 的要求 |
| --- | --- |
| `D:\Code\soft\Cursor\1.4.5\Cursor.exe` 的产品名为 Grok Build，版本为 3.33.23。`cursor.cmd` 和 `grok-build.cmd` 指向同一个桌面程序及启动脚本 | 用程序元数据、版本和启动目标判定应用。旧目录号 1.4.5 不能当作当前程序版本。保留 Cursor 搜索别名和旧项目映射，不重复注册 |
| `product.json` 仍使用 `cursor`、`.cursor` 和 `.cursor-server`。本机同时存在 IDE 的 `state.vscdb`、`Cursor\molten` 和 `Cursor\AgentStores` | 区分 IDE 历史和新窗口的数据来源。目录存在只说明有本地痕迹，不据此断定会话已导入或可互写 |
| 本机 `grok.exe` 和 `agent.exe` 均报告 `grok 1.0.92 (b06756fd6256)`，帮助列出标准输入输出服务、指定 ID 恢复和分支 | 两个名称不能直接算两种 Agent。其他机器上的 `agent` 可能仍指向旧版，须按实际命令目标、能力和记录格式识别 |
| 只按文件名统计本机默认 Grok 会话目录。409 个带 `summary.json` 的目录都有 `events.jsonl`，其中 366 个也有 `updates.jsonl`，43 个没有后者 | [当前读取器](grok_session.py)兼容旧 `updates.jsonl` 和新版 `events.jsonl` 等原生记录，保留关联文件。空任务和不完整记录须显式报告。上述数量来自文件名统计，不表示已经逐一验证正文或续聊 |

### 7.2 每个入口应走哪条路

| 目标 | 首选方式 | 成功条件和风险 |
| --- | --- | --- |
| 终端会话 | [`grok agent stdio`](https://docs.grok.com/build/cli/headless-scripting) 或显式选择官方非交互模式 | 官方明确终端交互、非交互与 ACP 共用会话机制。ACP 回复正文从更新事件收集，完成事件标记本轮结束。[`--resume` 续接、`--session-id` 新建、`--fork-session` 分支](https://docs.grok.com/build/features/sessions)三者分开。验证重开、工具与压缩点 |
| IDE 原有聊天 | 先在原项目核对历史，优先用官方插件和可用的原生打开方式 | 旧会话可读但未在新窗口出现时，保留原入口，显示待导入或无法匹配的原因。不得仅因新列表为空重建 |
| [Agents Window](https://docs.grok.com/build/agents-window/agent/agents-window) | 按本地、SSH、云端及工作树定位。优先核对官方导入和窗口实际托管的 Agent | [官方论坛对具体案例的回复](https://forum.cursor.com/t/forced-onto-beta-agents-window-canoptin-false-cannot-switch-back-to-default-history-split/179870)提到项目目录不可读和父会话未导入会影响历史。记录导入前后 ID、主从关系、失败原因，重试只补缺项 |
| 程序委派 | [Grok Build SDK](https://docs.grok.com/build/agents-window/sdk/typescript) 可创建、列出、恢复 Agent 并读取执行结果 | **云端 SDK 任务默认被筛掉**，可用 `Filter > Source > SDK` 查找。本地 SDK 恢复须使用对应存储。不能由云端筛选能力推断本地 CLI、SDK、IDE 会话自动互见。未经选择不转云端 |

**跨产品交接机会。** Grok 的[原生命令](https://docs.grok.com/build/modes-and-commands)可从 Claude Code 或 Codex 继续。优先比较这条路径和 MindSkiff 迁入的角色、工具记录、压缩、资产及桌面可见性。原生接手仍须有回执和回迁证据。导入设置与接手会话分开，不能顺带复制权限、环境变量或插件。

**升级验收。** 分别准备旧 Cursor IDE、旧终端、当前 Grok CLI、Agents Window 本地项目和远程工作树样本。检查同项目不同 ID、同名不同项目、旧对话漏导、父子顺序、重复导入、本地服务离线和来源筛选。分别验证能读、能续、能在指定窗口看到、能按原 ID 或新 ID 回迁。任何一步失败都要保留原始记录和原打开方式。

<a id="matrix"></a>

## 8. 会话流转矩阵与调用清单

### 8.1 怎样查一条方向

**本机矩阵。** `python mindskiff.py matrix --local` 列出 24 × 24 个有向组合。可加 `--from`、`--to` 和 `--json`。安装证据、可用的存储适配器、可运行的后台通道和桌面是否可见分别记录。“桌面复验”按迁出入口、目标桌面和实测版本登记。`desktop_replay` 记录完整历史、仅摘要、重启和回迁的结果。`host_replay` 单列宿主工具能读到迁入线程并续聊的证据，`host_live` 列出由宿主投递、MindSkiff 收件的条件。`host_return_replay` 记录接手之后回到桌面原会话和新分支的实际续聊，区分模型收到上下文和桌面轮次列表展示正文。反向迁移、其他共享存储的入口和原位投递须分别验证。复测数据见[本机验收](ACCEPTANCE.md#local-20261213)。

**如何在接收端继续。** 矩阵的“回执续聊”列和 `migration_resume_via` 给出本方向可选的后台执行端。用 `call --mode resume --to <执行端> --migration <迁移目录>` 继续，首次接手后可按 `--resume-job-id` 再次续聊。`migration_resume_replay` 单列经过真实后台续聊的来源、目标、压缩和计费方式。本机 20 个可接收历史的入口中，17 个有对应的后台续聊途径。其余 3 个是 Void、Grok Build IDE 和 Agents Window。Antigravity Desktop 需显式选择 `agy`，读取迁入的独立桌面库。可选路径仍受客户端版本、独立配置、模型和登录状态限制。详见[回执续聊验收](ACCEPTANCE.md#receipt-resume)。

**在哪里找回委派的工作。** 在接收方的桌面应用中打开对应项目，找到同一条会话，查看两轮对话。`dispatch_desktop_replay` 按接收端记录[后台委派后的窗口检查](ACCEPTANCE.md#dispatch-window)。MindSkiff 新建任务并按任务号续接，先核对两轮的原生会话 ID 一致，再检查窗口显示。切换发起方时这项记录不变。发起方自主调用、完成后唤醒主控和直接向已开窗口投递分别验收。

| 本机入口 | 迁出和接收历史 | 委派与续接 |
| --- | --- | --- |
| Codex、Claude Code、DSH、Kimi Code、OpenCode 的 CLI 和对应桌面，共 10 个 | 可双向交接，OpenCode 回原会话先入队 | 后台使用对应运行时，原位投递单独检查 Codex Desktop 和 Claude Desktop Code 的绑定 |
| Antigravity CLI、Grok Build CLI | 可双向交接 | ACP 新建和续接 |
| Aider | 按 Markdown 历史文件交接 | 显式 Go 模型，按文件续接，无原生会话 ID |
| Antigravity Desktop | 可双向交接。CLI 和桌面各有独立的本地库 | [原厂 ACP 已验证按 ID 接手独立桌面库](ACCEPTANCE.md#agy-acp)，须显式选择 `agy` 及对应目录。原生窗口接收、显示和续聊待验 |
| Void | 按[原生线程](https://github.com/voideditor/void/blob/main/src/vs/workbench/contrib/void/browser/chatThreadService.ts) ID 选取单个会话。默认配置只读，已关闭的独立配置可接收、回原线程、回新线程 | 普通和仅摘要两种历史均通过桌面续聊、重启及回迁。自定义模型须核实窗口和预留，否则界面显示的全文可能在模型请求中被截断。未提供无人值守委派 |
| Grok Build IDE | 3.33.23 沿用 Cursor 目录。按 composer ID 迁出。关闭独立配置后，可在已登记项目中接收一条开头摘要、完整问答或两者。原生状态齐全时可回原 ID 追加完整问答，也可新建保留开头摘要和公开问答的分支 | 目前只处理历史。后台新建、按 ID 委派和原位投递均未接通。不能借用 Grok CLI 会话 ID |
| Grok Build Agents Window | 按 Agent Host 会话 ID 读取 SQLite 和 JSON。按归档及当前消息的顺序还原正文，过滤重复摘要。多根项目指定主目录，其余根写入回执。关闭独立配置后可迁入完整公开问答，也可单独迁入一条摘要或在摘要后保留完整问答。原生状态完整的 v2 会话可回原 ID 或新分支。日常配置、旧版和单独的备份只读 | 与 IDE、Grok CLI 分开定位。随包检查器已读回轮次与模型消息，登录后显示、原生续聊及委派待验 |
| Grok App | [RongleCat 0.2.50](https://github.com/RongleCat/grok-app/tree/v0.2.50) 是 Grok Build 的第三方桌面前端。按侧栏 ID 迁出。已关闭的 `independent` 配置可迁入，侧栏与 CLI 历史配对后可回原 ID 或新建分支。日常目录和未配对的记录只读 | 通过应用[本地接口](https://github.com/RongleCat/grok-app/blob/v0.2.50/docs/llm-wiki/session-api.md)新建、按 ID 续接。要求宿主在线且项目已信任。真实宿主已验证新建、按任务 ID 续接、收件和确认。重开后同一会话可见两条任务的首行和两轮回答，完整请求保留在原生记录中。已开窗口原位投递待验 |
| ZCode | 按 ID 读取，独立配置可迁入、回原 ID 和投影到新分支。随包运行时 0.16.9、0.18.4 均通过完整历史和仅摘要续聊。4.2.0 桌面通过[项目登记、重启、续聊和重复回迁](ACCEPTANCE.md#zcode-window) | 日常库与旧版精简结构只读。本机安装版 3.14.5 受最低版本限制。4.2.0 要在同一配置下登记对应项目，未验其他托管 Agent |
| TRAE IDE 3.5.28 | 本机国际版按 VS Code Chat 导出 JSON 的原字节摘要识别来源。目标可[生成手动交接文件](docs/guide.md#trae-file)，启用对应命令后由人导入。续聊后另存，核对请求 ID、前缀及完成状态，再回原会话或新分支 | 未登录的独立窗口未显示聊天导入或导出命令。[已验证文件与随包聊天模型的读写](ACCEPTANCE.md#trae-file)。生成文件不计为桌面收到任务。导出文件无原生会话 ID。不可推定[国内版 Markdown 导出](https://developer.volcengine.com/articles/7622875956130414634)、国际版 Agent 和 SOLO 互通 |
| Gemini App | 从 [Takeout 的 Gemini Apps 活动](https://support.google.com/gemini/answer/16920332)中按聊天链接末段 ID 筛选，限定受支持的 JSON 格式 | 来源只读。接收时支持[生成背景材料](docs/guide.md#manual-context)，在 Gemini 新聊天附上文件后，从 Takeout 按 ID 核验首轮交接码并取回新增问答。无法凭此 ID 在 Gemini CLI 续接 |
| WorkBuddy 5.4.4 | 按 UUID 或单会话 JSONL 读出。独立配置支持写入、回原 ID、另存新会话和随包运行时续聊 | 日常配置只读。独立配置冷启动未自动收录 JSONL，`workbuddy-index` 可显式沿用同项目参考会话的账号登记。已验索引写入，登录后的侧栏显示待验 |
| Grok Bot | [按侧栏 ID 只读迁出单人聊天缓存](docs/guide.md#grok-bot-cache)，校验末条记录与时间 | 可能缺少早期消息。只交接文字，无法写回缓存或通过此 ID 续聊 |
| TRAE SOLO | 可生成手动附加的明文材料，缺少已验证的单会话读取与恢复路径 | SOLO 以 TRAE 内的模式计入，不代表安装了另一个程序 |

**本机 24 个入口共有 576 个有向组合，含同端复制。** 18 个入口支持正文和压缩记录，对应 324 个方向。加入 Grok Build IDE 和 Agents Window 后，另有 76 个方向已用完整公开问答验证，合计 400 个可往返方向。满足回迁条件时，360 个方向直接追加，40 个进入 OpenCode 原会话队列。TRAE IDE、Gemini App 的导出文件和 Grok Bot 的本地缓存各可迁往 20 个目标，另计 60 个单向组合。460 个方向均已用合成历史验证迁前和接收后压缩，[920 个存储组合全部通过](ACCEPTANCE.md#compact-matrix)。通过用例按处理端和输入分为 64 组，摘要和续答共发送 128 次 Go 请求，组内只复用完全相同的请求。

另有 23 个方向支持生成 TRAE 手动交接文件，其中 20 个可用另存的续聊文件回迁。23 个来源的两种压缩时机均已验证文件生成。后台续聊另计，23 个来源与 17 个目标共 391 个方向均通过[双轮回执续聊](ACCEPTANCE.md#receipt-resume)。其中 48 个方向使用原生模型，159 个直连 Go，184 个经隔离测试网关使用 Go，桌面可见性另验。余下 93 个组合的限制见 `transfer_blockers`。其中 24 个组合来自 TRAE SOLO，尚无经验证的读取路径。另有 23 个来源各对应 Gemini App、Grok Bot、TRAE SOLO 三个目标，共 69 个组合。它们支持[手动交接材料](ACCEPTANCE.md#manual-context)，仍缺少原生写入证据。`manual_context` 单列压缩渠道和回迁条件，默认不代替原生迁移。生成文件、模型读到交接码、接收方在桌面上可见和原生续聊分别验收。

本机有 16 个后台委派接收端，其中 15 个按原生 ID 续接，Aider 按文件续接。TRAE SOLO 和 Grok Bot 的手动材料不计入读写入口或后台接收端。实际模型、桌面可见性和回调的证据分别记录。

**剩余接口的判定依据**

- Grok Build 3.33.23 的 [Agents Window](https://docs.grok.com/build/agents-window/agent/agents-window) 和 [CLI 会话](https://docs.grok.com/build/features/sessions)各自定位。随包旧聊天迁移器读取本机合成 IDE 记录时，还要求可解码的原生会话状态。IDE 快照保留已知关联记录和原始字节。原生状态缺失或损坏时，只迁出可读正文并在回执中列明原因。回原 ID 要核对旧记录及已追加轮次，不能把新增压缩点或半轮对话改写成普通问答。恢复迁出时的原件须使用新目录。新增问答须同时进入聊天记录和模型可读历史。已用随包迁移器离线验证原 ID 和新分支，两次都能从 Agent Host 的记录找回新增口令。[Agents Window 离线写入](ACCEPTANCE.md#grok-agents)同时维护会话元数据、聊天轮次和供模型读取的消息。原 ID 回迁要核对私有记录和已追加增量，新分支允许保留开头的公开摘要及完整问答。已用 Go 核对 DSH 迁入两个窗口的模型消息和回迁增量，也用 Aider 实测两种压缩和回迁后的再次接手。两个 Grok Build 窗口均待登录后验证显示与原生续聊。

- [TRAE 国内版变更记录](https://docs.trae.cn/ide_changelog)列出 SOLO 多任务面板的导出入口。要接入本机国际版，仍需能证明会话归属与顺序的本机导出样本。VS Code Chat 文件仅含聊天导出结构，不能证明 SOLO 的会话归属。导入再导出时会话 ID 可变，回迁须核对原件和逐轮请求 ID。无法核对时只保留原件，停止写回。
- [WorkBuddy 开放接口](https://open.workbuddy.cn/docs/openapi)需单独的 OAuth 授权，按消息标识分页。要验证指定会话完整性和投递对象，须有授权的测试会话。
- [Grok Bot](https://docs.grok.com/grok-bot/overview) 有独立云端环境。[MCP](https://docs.grok.com/grok-bot/mcp) 可接工具。[推理钩子](https://docs.grok.com/grok-bot/inference-hooks)中的 `session_id` 由同一 Bot 下多个聊天和成员共用，不能作为续聊或投递某条聊天的地址。
- Gemini App 有 [Takeout 导出](https://support.google.com/gemini/answer/16920332)，MindSkiff 支持[两种活动记录格式](docs/guide.md#gemini-takeout)。保存选中会话的活动原文后按时间重排可读内容。合成活动迁出与接手端续聊已验，真实导出完整性、回原 ID 和桌面导入均待验。Google 的[聊天导入说明](https://support.google.com/gemini/answer/16868299?hl=en)列举的是 ChatGPT 和 Claude 导出的 ZIP。MindSkiff 生成的单会话快照缺少受支持的导入依据，不能计为 Gemini App 可写。

**市场清单的规划口径如下。**

行是发起或迁出入口，列是接收或迁入入口。每个方向分别判断**迁入、回原会话、回新会话、后台新建、按 ID 续接、原位投递、桌面显示、CLI 打开、结果回传、自动继续**。反向主动发起须独立验证。相同入口之间，流转指创建副本，委派指同一应用的不同会话。

为便于阅读，以第 6 节的具名入口为行列，合并证据相同的格子。下表给出各组的有向组合数。每个格子都要逐项判断上述能力，数量不表示已经可用。

| 发起 ↓ / 接收 → | 原有 CLI 8 | 原有桌面 5 | 新增 CLI 15 | 新增桌面 22 | 合计 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 原有 CLI 8 | 64 | 40 | 120 | 176 | 400 |
| 原有桌面 5 | 40 | 25 | 75 | 110 | 250 |
| 新增 CLI 15 | 120 | 75 | 225 | 330 | 750 |
| 新增桌面 22 | 176 | 110 | 330 | 484 | 1,100 |
| 合计 | 400 | 250 | 750 | 1,100 | **2,500** |

新增 CLI 为第 6.3 节的 15 个 CLI，新增桌面为第 6.2 节的三个新增入口和第 6.3 节的 19 个桌面入口。共 2,450 个跨入口方向和 50 个同入口方向。切换主机、账号、版本、模型渠道和窗口的测试条件另记，不把同一产品的每个安装实例都算作新产品。

**回迁后继续。** 原会话和新分支应分别生成可定位的回执。有后台执行端且可以核实原会话库时，用户能直接凭回迁回执提问。系统须核对项目、目标会话身份、迁出快照和带回的增量。原会话、新分支和排队待载入的消息分别验证。验收时把随机口令仅写入迁出后的新增问答，检查回迁后的模型能否读到这段新增内容。

### 8.2 流转矩阵

下表保留首批 13 个入口、8 种存储格式的历史基线。每个产品格适用于第 6.2 节该系列的**原有入口**。表中“同”指同格式打开或复制，“转”指跨格式迁入，“队”指回到原 OpenCode 时需要原会话消费队列。其余原 ID 回迁使用直接追加。证据为[合成存储用例](LOSSLESS-ACCEPTANCE.md)，单独的桌面和模型验证见第 10 节。

| 从 ↓ 到 → | Codex | Claude Code | OpenCode | DSH | Kimi | agy | Grok CLI | Gemini CLI |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Codex | 同 | 转 | 转 | 转 | 转 | 转 | 转 | 转 |
| Claude Code | 转 | 同 | 转 | 转 | 转 | 转 | 转 | 转 |
| OpenCode | 转·队 | 转·队 | 同·队 | 转·队 | 转·队 | 转·队 | 转·队 | 转·队 |
| DSH | 转 | 转 | 转 | 同 | 转 | 转 | 转 | 转 |
| Kimi | 转 | 转 | 转 | 转 | 同 | 转 | 转 | 转 |
| agy | 转 | 转 | 转 | 转 | 转 | 同 | 转 | 转 |
| Grok CLI | 转 | 转 | 转 | 转 | 转 | 转 | 同 | 转 |
| Gemini CLI | 转 | 转 | 转 | 转 | 转 | 转 | 转 | 同 |

原有 169 个方向含 146 个跨格式方向、10 个跨入口同格式方向、13 个同入口副本。市场清单中涉及新增入口的 2,331 个方向需按本机证据逐项更新。同产品先查能否复用原会话，跨产品先查是否有原生接手方式。回新会话、密文绑定、图像附件、子会话、桌面展示和当前版本真实续聊均不得从“同”或“转”推定通过。

| 优先方向 | 先尝试的方式 | 回来时独立核对 |
| --- | --- | --- |
| Codex 多目录 ↔ DSH 单目录 | 保留全部根目录映射，选有明确任务归属的主目录 | 两种方向都验原 ID 和新分支，检查未挂载目录以及原压缩和签名 |
| Codex 或 Claude Code → Grok CLI | 对比 Grok 原生接手与可恢复的完整迁入 | 原端只出现一次新增内容，旧密文、签名仍可读取 |
| Grok Build IDE ↔ Agents Window | 当前项目下，两个关闭的独立配置可互迁完整问答，支持一条开头摘要。原厂旧聊天导入另查 ID 和工作树 | 已验手动双向迁移、回原 ID 和新分支。CLI 与两个桌面之间的四个方向已验离线存储，窗口显示和原生续聊另验 |
| agy ↔ Antigravity App | 匹配同一账号、会话、项目与主机，检查实际记录是否共享 | 若在不同机器，核对远端副本、文件引用和展示窗口 |
| Copilot CLI ↔ Copilot App ↔ VS Code | 对每一对分别尝试按原生会话打开 | 三个入口共六个跨入口方向，区分本地与云端及实际能否回原 ID |

### 8.3 调用清单

先在第 6 节确认**发起端**能否调用插件或 MCP，再用下表查**接收端**。发起能力、接收能力和结果送回三者都成立，才构成一条可用方向。下表的 CLI 路径不自动算作对应桌面路径。

| 接收方 | 后台新建 | 按 ID 续接 | 已开会话原位投递 | 完成信号与桌面检查 |
| --- | --- | --- | --- | --- |
| Codex | 现有 `exec`，目标 App Server | 现有 CLI 恢复，目标 `thread/resume` | Codex Desktop 向本机另一个空闲线程投递已验证。宿主发送，MindSkiff 收件。旧 Bridge 管道本机探测失败 | 先查线程、项目和上次轮次 ID。匹配主控线程和委派原文，只收下一轮已确认的最终答复 |
| Claude Code | 现有非交互命令，目标 SDK | 原 ID 恢复，分支另选 | Bridge 只验过本地 Desktop Code | SDK 结果或本轮回复，查原生索引 |
| OpenCode | ACP 新建，目标服务 API | Desktop 2.4.2 随包运行时已验 `session/load` | 同服务、同会话、同窗口待验 | 独立库中两轮收件、确认、原生导出和窗口查看均通过。回迁入队与模型消费单列 |
| DSH | 现有 ACP，目标 SDK。第三方模型按 ACP 提供的选项显式选择 | 随包运行时已验 `session/resume` | 待验 | 同一项目及 `DSH_HOME` 下通过两轮收件、确认和桌面查看 |
| Kimi Code | ACP 新建 | CLI 2.3.1 已验 `session/load` | 待验 | 同一项目及 `KIMI_CODE_HOME` 下通过两轮收件、确认和桌面查看 |
| agy、Grok CLI、Gemini CLI | 现有 ACP 新建路径 | 逐一查 `session/load` 声明 | 各桌面待验，Gemini CLI 无已确认配套桌面 | 收集更新与结束事件。Grok 桌面按第 7 节处理 |
| Grok App 0.2.50 | 宿主本地接口，须已信任项目 | 按原任务号或侧栏 ID | 待验 | 收件、确认、重启后查看和配对 CLI 历史核对均通过 |
| Aider | 指定 Go 模型新建独立历史文件 | 按历史文件标识恢复 | 无 | 校验原文件前缀、原生新增提问和回答 |
| Grok IDE / Agents Window | 本地桌面入口待验，云端 SDK 有新建接口 | SDK 可按 Agent ID 恢复自身记录，IDE 旧历史另验 | 待验 | 分别核对 SDK 运行结束、来源筛选和实际可见的桌面记录 |
| Copilot、Cline、MiniMax Code | 优先各自 SDK | Copilot 有官方恢复路径，其余按版本核对 | 待验 | 按任务或会话取结果，单验每个桌面入口 |
| Devin、Kiro、Junie、TraeCode、WorkBuddy Code、Qoder、Qwen Code、Kilo、Vibe | 第 6.3 节所列 ACP、服务或命令候选 | CLI 可恢复与 ACP 可恢复分别查，未声明时不启用该模式 | 待验 | 按各自协议取事件或进程结果，保留宿主、项目和版本 |
| ZCode | 隔离配置中以 `plan` 模式新建，按指定的 `provider/model` 核对默认选择 | 核对原项目、已绑定的模型和返回 ID | 未接入 | 以同 ID 的完成事件和最终回答为准。4.2.0 独立配置下，后台新建和按任务号续接的两轮对话出现在同一条侧栏会话里 |
| Hermes、OpenClaw | 分别核对原生命令、ACP、网关 | 以各自原生标识和运行位置定位 | 待验 | 绑定对应服务与会话，外部消息渠道保持独立 |
| WorkBuddy 办公 | 随包运行时在独立目录按指定模型新建纯文本任务 | `--resume` 绑定原生 UUID，核对项目、模型和本次增量 | 未接入 | 测过收件和确认。[助手消息接口](https://open.workbuddy.cn/en/docs/openapi)的消息 ID 仅供增量查询，未启用 OAuth |
| Grok Bot | 未确认接收接口 | 未确认 | 未确认 | 能作为主控调用工具时，仅开放已证实的发起能力 |

例如 Kimi CLI 请 Codex 桌面审查代码，若选“后台新建并在桌面可见”，要核对新线程和桌面项目。若选“直接发给已开的对话”，则须由指定线程接收并回答。Codex 主动反过来请 Kimi 工作是另一条方向。任一方向都要再验主控是否收到结果，以及是异步继续还是本轮等待返回。

实际能力记录使用“已实测、仅有实现、官方有接口、待核、受限、不适用”，并附客户端与运行时版本、主机、条件、时间、失败原因和可复查的样本。原生接口存在时仍要说明 MindSkiff 是否接通。未测试的格子不能显示为支持或不支持。

<a id="remote"></a>

## 9. SSH 远程协作的可行性与成品范围

**本轮暂缓。** 保留以下设计，不实施远端操作，不计入本机验收。

**结论**　让本地中控通过 SSH 管理无图形界面主机的 Agent，有可行的实现路径。能否让另一台电脑上的原生桌面显示、继续或直接接收这条会话，取决于它是否连接了同一个远端运行环境，以及能否识别并打开目标会话。本节为方案与验收要求，本轮没有连接远程主机或实施模块。

### 9.1 三台机器各做什么

| 角色 | 职责 | 需要拿到的证据 |
| --- | --- | --- |
| A · Windows 中控机 | 选择执行主机、展示设备、Agent、项目与会话，发起或观察委派、流转、回迁 | 任务号、目标绑定、交接回执、执行与回报状态 |
| B · 无桌面的 Linux 主机 | 运行获授权的 Agent 和原生服务，保存远端会话与工作目录 | 哪个远程用户、哪个目录、哪个原生 ID 实际执行了本轮，结果能否重读 |
| C · Windows 桌面机 | 用原生 Desktop 连接 B，在相应远端项目中显示、续接或接收消息 | 指定实例实际打开的远端身份、项目与会话，以及本轮可核对的消息或回执 |

**A 委派 B 审查代码，C 查看过程。** A 指定 B 上的工程和 C 上连接 B 的窗口。如果 C 能列出 B 创建的会话，可直接按原生 ID 打开。若只能从 C 的远程项目发起，则由 C 上获授权的原生插件请求 B 创建会话，再把真实 ID 回报 A。两条路径须事先选定。只有执行结果、没有 C 端证据时，A 显示“B 已完成，C 尚未确认显示”。

若 C 没有可用的原生打开接口，可给出原生定位步骤，让人在 C 确认显示。要实现 A 自动打开或向 C 的特定聊天原位投递，仍需 C 可用的插件或受支持的接收接口。单凭 A 能 SSH 登录 B，不能控制 C 的应用。C 离线期间保留待收结果，不在 A 新开对话代替 C。

### 9.2 不同桌面怎样找对实例

| 桌面产品 | 已有官方依据 | MindSkiff 所需定位与验证 |
| --- | --- | --- |
| Antigravity App | [SSH 文档](https://antigravity.google/docs/ssh/)说明每个远程主机有独立窗口，工具、项目与定制项在远端运行。支持 Windows 桌面 2.33.0 及以上，远端需符合 Linux 架构、系统库、转发与目录要求 | 按桌面设备、应用实例、窗口、SSH 连接、远端用户、项目及会话定位。关闭窗口后核对远端任务是否仍在，重连时重新绑定，不能选最近活动窗口 |
| Codex | [远程连接文档](https://learn.chatgpt.com/docs/remote-connections)说明桌面可通过 SSH 管理远端 App Server，远端须安装并认证 Codex，登录环境能找到命令 | 按集成应用内的连接、远端项目、工作树和线程定位。同一桌面可同时有本地和远端项目。独立启动的服务能否与桌面共享线程需实测 |
| Grok Build | [Agents Window](https://docs.grok.com/build/agents-window/agent/agents-window)列出本机、SSH 主机和云端环境 | 核对执行环境、工作树、Agent 及本次运行。让手机控制终端或把工作发到云端均不能作为 C 展示 B 会话的证据 |
| 其余 Agent | 逐一核对原生远程项目、可附着的服务、稳定会话 ID 和插件运行位置 | 缺少原生远程桌面支持时，可单列远程 CLI、手动迁回本地桌面等能力。明确资料实际复制到了哪里 |

### 9.3 可独立使用的 SSH 模块应交付什么

- **连接与发现。** 管理授权连接、核对主机身份，分别列出每台主机可用的 Agent、版本、运行渠道及可关联的桌面实例。按远端账号隔离，凭据留在对应环境。不公开暴露原生服务，不依赖 B 运行图形界面。
- **四种方向。** 本地到本地、本地到远端、远端到本地、远端到远端。每个方向都能查实际可用的委派与流转方式，跨主机传输仅限已选资料。远端主动发起时也必须有可用的回传通道。
- **委派和回报。** 远端运行可追踪，能按原任务号查状态、处理授权、补充、取消和重连。网络中断后先用原生 ID 核对，不重复执行。无法确认时保留未知状态。
- **手动流转与回迁。** 核对两端路径、账号、目标项目及需要传输的附件。按第 4 节保存原生数据、验证传输完整性、支持回原 ID 或新分支。中断后可继续或安全放弃，未完成的副本不进入正常历史。
- **桌面和中控验收。** 展示设备与执行主机分别选择，主控会话、委派树、审计和实际计费池可追溯。能定位原生项目并看到完整一轮的任务、答复和后续追问。桌面离线或无法接收时明确哪一步未完成。

### 9.4 先用两台机器验证，再补三机验证

第一阶段由 **A 同时承担 C 的展示职责**，B 仍是真实的无界面 Linux 主机。使用独立测试项目和合成材料。Antigravity 与 Codex 分别执行，不共享通过结论。

| 步骤 | 在 A 和 B 做什么 | 通过条件 |
| --- | --- | --- |
| 1. 排除串项目 | A 保留本地同名项目，再用 Desktop 连接 B 的远端项目。分别打开两个 Antigravity 窗口及 Codex 的本地和远端项目 | 同名项目仍可分辨，回执能确定运行在 B，A 本地文件未被误改 |
| 2. 双向委派 | A 主控委派 B 新建、按 ID 续接，再由 B 的主控反向委派 A。分别测试异步和停等 | 每轮对应唯一结果，来自正确主机。A 的目标远程桌面能找到 B 的会话，重开后可追问 |
| 3. 原位投递 | 向 A 上连接 B 的指定已开会话投递，保留另一窗口作为对照 | 只有指定对话收到并回复。若接口不支持，明确受限且未另起会话，此项不计通过 |
| 4. 往返迁移 | 源会话留一个事实，压缩后迁入另一端，再增加第二个事实。分别回原会话、回新会话并重复一次 | 两条路径按预期保留历史和增量。原客户端重开可回答需结合两个事实的问题，密文和签名原样可核 |
| 5. 断线与冲突 | 执行中断开连接、关闭展示窗口、重连。另测两端都有新增、目录失效和回调重复 | 不因重连重复派发任务或注册项目，核对实际扣费。状态无法确认时可查原记录，冲突不覆盖任一侧，结果回到正确主控 |
| 6. 区分执行与回传失败 | 分别模拟 B 无法启动、执行报错或超时，以及 B 已完成但 A 未收到回报 | 区分未启动、执行失败、结果未知和回传待恢复。保留任务号、已生成的会话 ID、错误及部分产物。只回迁可核实的完整记录。回传失败只补送原结果，不重跑 |
| 7. 核对中控 | 从根会话追踪上面产生的任务、主机、会话 ID、回报和额度来源 | 每次委派与回迁都能还原，后台完成与桌面确认分别有依据 |

第二阶段再用独立的 C 验证设备授权、C 专属窗口定位、C 离线与重新连接、A 和 C 同时查看 B、两端竞争写入及回执隔离。另用两台独立远端验证远端到远端。A 兼任显示端的结果只覆盖两机路径。

<a id="evidence"></a>

## 10. 已有证据与审阅边界

| 事项 | 现有依据 | 还缺什么 |
| --- | --- | --- |
| 历史迁移 | [本机验收记录](ACCEPTANCE.md#local-20261213)区分本机与兼容格式。原有带压缩点的兼容样本含未安装的 Gemini CLI，覆盖 361 个读写组合、76 个保留来源不变的迁出组合和 196 个原会话回迁存储组合。本机 Grok Build IDE 与 Agents Window 各已验迁往 18 个常规入口，接收 22 个来源，其中 20 个可写来源另验回原 ID 或原队列及新分支。本机 13 种存储另验[连续两次回迁和重试](ACCEPTANCE.md#successive-returns)，169/169 个组合通过。OpenCode 2.4.2 已验证同 ID 下一轮按序消费两批回迁 | TRAE SOLO 的单会话读取、三种只读来源的写回、Grok Build 登录后显示与原生续聊、TRAE 手动导入及各客户端的独立验证 |
| 压缩与私有字段 | 已实现源端、接收端压缩及显式 Go 计费，已验[两种压缩时机的 920 个组合](ACCEPTANCE.md#compact-matrix)。Claude Code 超长历史经 Go 分块合并后，[原厂 agy ACP](ACCEPTANCE.md#agy-acp) 在独立桌面库仅凭摘要接手。按会话 ID 和任务 ID 先后续聊，三次增量回迁均保留原始前缀。Grok Build IDE → Aider 两种时机都用 Go 压缩，仅凭摘要连续两轮答对口令。Grok App → Aider 迁前仅摘要，回原会话后能答出增量中的新口令。DSH → Grok App 迁后仅摘要也已验证。DSH → Grok Build IDE 和 Agents Window 均用 Go 验证了超窗分块、两种压缩时机、仅凭摘要答对口令和回迁。另验 DSH 原生迁前压缩写入 IDE，Grok Build CLI 从 IDE 接手续聊并回迁。IDE 经原厂迁移器导入 Agents Window 前后，Aider 都能读到开头摘要并续聊 | 加密字段换 ID 后能否继续使用，逐客户端核验 |
| 后台委派 | [CLI 与 MCP](mindskiff_mcp.py)共用任务、父子关系、收件与授权。可生成 Codex、Claude 插件包和 DSH 技能。[接收端实测](ACCEPTANCE.md#dispatch-window)单列两轮委派在桌面的可见性 | 宿主安装、反向发起、即时桌面回调须分别验证 |
| 直接对话 | 已合入 [Bridge](bridge/cli.py)，可绑定单端或双端。本机 Codex Desktop 已验证[宿主投递、收件、确认及回迁](ACCEPTANCE.md#codex-host) | 原 Bridge 的 Codex 管道探测失败。旧版验收记录只说明当时版本的表现 |
| 桌面显示 | DSH → Kimi Desktop、OpenCode Desktop、Void、Grok App、ZCode 4.2.0，以及 Kimi Code CLI → DSH Desktop。在独立配置下用完整历史和仅摘要两种输入通过[续聊、重启后窗口显示和回迁](ACCEPTANCE.md#desktop-replay) | 原生窗口列表、重启后继续、跨项目定位按具体产品验收 |
| 额度 | 中控台支持手动登记共享额度和周期预测。Go 的直接注入、回环测试与会话材料测试分别记录 | 目前没有各厂商统一的自动采集，不能把 Go 消耗当作原订阅用量 |

**留给审阅的选择**　主清单是否调整，第 6.4 节哪些候选追加，哪些现有授权允许自动再委派或唤醒主控，以及哪些只提供第三方桌面宿主的产品可接受这种展示方式。上述选择不改变三种调用方式分别标注、手动切换主控、保留原件和禁止静默替代的要求。

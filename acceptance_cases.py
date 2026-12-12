"""Versioned acceptance scenarios and the directed client coverage they require."""

from dataclasses import dataclass
from itertools import permutations

from test_transfer_matrix import SOURCE_ALIASES, STORAGE, TARGET_ALIASES


CLIENTS = SOURCE_ALIASES
DESKTOPS = tuple(alias for alias in CLIENTS if alias.endswith("-desktop") or alias in ("void", "zcode", "workbuddy", "grok-app"))
DIRECTED = tuple(permutations(CLIENTS, 2))
CLONES = tuple((alias, alias) for alias in TARGET_ALIASES)
STORAGE_ALIAS = {}
for alias in CLIENTS:
    STORAGE_ALIAS.setdefault(STORAGE[alias], alias)


@dataclass(frozen=True)
class Scenario:
    requirement: str
    name: str
    assertion: str
    automation: str = "offline"
    runner: str = ""


@dataclass(frozen=True)
class NativeFormat:
    read: str
    write: str
    resume: str
    return_delta: str


# Aliases share a native store only when STORAGE maps them to the same key;
# opening and continuing a conversation remain distinct client checks.
NATIVE = {
    "zcode": NativeFormat("按项目和会话 ID 从 ZCode SQLite 原生快照读取记录",
                           "写入独立 .zcode SQLite 会话并按目标 ID 核对消息与分段",
                           "在 ZCode 会话列表按 ID 重开并续聊",
                           "按原会话 ID 追加迁移增量，核对原消息与分段并验证重复回迁幂等"),
    "workbuddy": NativeFormat("按独立 WorkBuddy 配置中的 UUID 读取 JSONL 原会话",
                               "在独立配置的 projects/<slug>/<uuid>.jsonl 写入新会话并核对消息顺序",
                               "使用 WorkBuddy 随包运行时 --resume 按 UUID 读取和续接",
                               "按回执中的原 JSONL 文件追加目标增量，核对原字节前缀及重复回迁幂等"),
    "void": NativeFormat("从独立配置目录按线程 ID 读取单个 JSON 对象",
                          "关闭该配置的窗口，写入新线程并核对其他线程原件",
                          "在 Void 历史中重新打开同一线程并续聊",
                          "按原 ID 追加增量，核对旧消息和相邻线程，重试无重复"),
    "codex": NativeFormat("通过 App Server 按线程 ID 取得原始 rollout",
                          "导入并读取目标线程，核对 rollout 和压缩兼容标记",
                          "按线程 ID 恢复并读取最早一页",
                          "通过 App Server 追加正文和可识别的压缩标记，核对旧 rollout 字节"),
    "claude": NativeFormat("按会话 UUID 读取 JSONL，核对可归档的会话专属文件",
                           "核对 JSONL 父链、项目目录和压缩事件",
                           "在原项目按 UUID 续聊",
                           "在原 UUID 的 JSONL 末尾追加并接上父链，核对旧字节"),
    "opencode": NativeFormat("用原生导出读取隔离 SQLite 会话",
                             "用原生导入写入 SQLite，再按目标 ID 导出",
                             "以原生会话 ID 打开并核对待处理输入和后续持久历史",
                             "核对原 ID 的持久输入队列、幂等入队和已结算历史；续聊时核对实际消费"),
    "dsh": NativeFormat("按会话 ID 解压 Zstandard 并核对事件流",
                        "核对目标压缩日志和 turn 事件",
                        "在相同项目与 DSH_HOME 下按 ID 恢复 turn",
                        "追加闭合 turn 与压缩事件，核对原 Zstandard 字节前缀"),
    "kimi": NativeFormat("按项目和会话 ID 读取 Kimi wire，核对状态关联",
                         "核对 wire 中原生压缩事件的内容与位置",
                         "按会话 ID 恢复并核对压缩前后事实",
                         "核对原 ID 的 wire 和状态同步，保留旧日志字节"),
    "agy": NativeFormat("按会话 ID 从 SQLite 导出步骤",
                        "读取目标 SQLite 步骤、顺序和压缩记录",
                        "在 Antigravity CLI 内按会话 ID 打开并续聊",
                        "在 SQLite 事务中追加步骤，核对原步骤未改动"),
    "agy-desktop": NativeFormat("按桌面会话 ID 从独立 Antigravity SQLite 导出步骤",
                                 "读取桌面目标 SQLite 步骤、顺序和压缩记录",
                                 "在 Antigravity Desktop 会话列表按 ID 打开并续聊",
                                 "在桌面 SQLite 事务中追加步骤，核对原步骤未改动"),
    "grok": NativeFormat("读取会话更新日志、摘要及压缩检查点",
                         "核对模型历史、更新日志和压缩检查点",
                         "在 Grok CLI 中按会话 ID 打开并核对摘要后的上下文",
                         "追加原会话的消息与检查点，核对摘要和模型历史"),
    "grok-app": NativeFormat("按侧栏 UUID 读取 Grok App 会话索引和消息，核对关联 CLI 历史",
                             "在独立配置中写入侧栏和 CLI 历史，校验两端 ID、消息与标题",
                             "在独立 Grok App 配置的会话列表按 UUID 重开并续聊",
                             "用回执定位原 messages.json 与 CLI 记录，追加增量并更新侧栏索引"),
    "gemini": NativeFormat("按 UUID 定位项目，读取旧 JSON 或当前 JSONL",
                           "在当前 JSONL 落盘，核对项目索引、摘要及空压缩边界",
                           "在原项目用 gemini --resume 按 UUID 续聊",
                           "核对原 UUID、JSONL 前缀与新增记录；旧 JSON 先由客户端升级"),
    "aider": NativeFormat("按会话文件 ID 读取原生 Markdown 历史",
                           "核对目标 Markdown 文件 ID、消息顺序及压缩记录",
                           "在 Aider 项目内按原文件 ID 重开并续聊",
                           "向原 Markdown 会话追加目标增量，核对旧字节和重复导入幂等"),
}


def route_plan(source, target):
    a, b = STORAGE[source], STORAGE[target]
    origin, destination = NATIVE[a], NATIVE[b]
    relation = ("clone" if source == target else "shared-storage" if a == b else "cross-storage")
    steps = [
        {"id": "read-source", "action": origin.read, "expect": "源 ID、顺序与原生记录一致，迁出后原记录仍可读"},
        {"id": "write-target", "action": destination.write, "expect": "目标回执、原生 ID、正文、压缩位置与摘要一致；重试不重复"},
        {"id": "reopen-target", "action": destination.resume, "expect": "重开同一目标 ID，核对最早和最新历史"},
        {"id": "continue-target", "action": "在目标 ID 提交依赖压缩前后事实的验收题，再关闭并重开",
         "expect": "请求包含对应事实，新回答持久化到同一 ID"},
        {"id": "return-origin", "action": origin.return_delta,
         "expect": "使用首次迁移回执，仅把目标增量回到原 ID；空增量不写，重复回迁不重复，目标历史保持不变"},
        {"id": "reopen-origin", "action": origin.resume, "expect": "按原 ID 续聊，同时核对源事实与 B 的新事实"},
    ]
    if source == target or a == b:
        steps[1]["expect"] += "；在隔离目录核对源与目标是独立会话"
    if source == "claude-desktop":
        steps[0]["action"] = "分别通过 Desktop Code 的 local_ ID 和索引文件找到 Claude JSONL，核对底层 UUID 和项目"
    if target in DESKTOPS:
        steps[2]["action"] = f"在 {target} 的桌面会话列表打开目标 ID，翻到最早记录和各压缩点"
    if source in DESKTOPS:
        steps[5]["action"] = f"在 {source} 的桌面会话列表重开原 ID 并续聊"
    return {"source": source, "target": target, "relation": relation,
            "sourceStorage": a, "targetStorage": b,
            "roundtripAliases": [STORAGE_ALIAS[a], STORAGE_ALIAS[b]], "steps": steps}


FORWARD = "forward"
RETURN = "return"
OFFLINE = "offline"
RUNTIME = "runtime"
ACCOUNT = "authenticated"
DESKTOP = "desktop"

# A runnable row must name the runner that produces its evidence. Rows without
# a runner remain visible in every report, even in a run with no regressions.
DIRECTION = (
    Scenario("R01", "forward-native-id", "公开入口写入；在目标存储中读取同一 ID", RUNTIME, FORWARD),
    Scenario("R01", "forward-repeat", "对同一来源重复调用，目标 ID 稳定，无重复导入", RUNTIME, FORWARD),
    Scenario("R01", "source-use-by-native-id", "原生客户端可打开源 ID 及读取第一页和最早页", RUNTIME),
    Scenario("R02", "full-history-equivalence", "逐条比较对话结构和压缩事件，在目标原生界面沿正确分支检查完整历史", RUNTIME),
    Scenario("R03", "associated-state-equivalence", "复查会话的非对话数据、资产和私有字段，分别记录目标可使用与原端可恢复的范围"),
    Scenario("D01", "portable-text", "合成用户和助手文本、顺序及 Unicode 一致", RUNTIME, FORWARD),
    Scenario("D01", "all-roles-and-blocks", "系统、开发者、用户、助手、混合块、相邻同角色、空字段、换行、Markdown、关联 ID 逐项一致"),
    Scenario("D01", "historical-instructions", "历史指令类型和正文保留，迁移中不执行"),
    Scenario("D02", "two-compactions", "明文摘要及空边界各一次，位置和压缩后正文一致", RUNTIME, FORWARD),
    Scenario("D02", "zero-and-one-compaction", "分别以零个和一个压缩点迁移，记录与位置精确相等"),
    Scenario("D02", "private-checkpoint", "加密压缩原字节与引用匹配，私有字段可恢复"),
    Scenario("D02", "pagination", "原生读取器可逐页翻至最早历史，边界可定位", RUNTIME),
    Scenario("D02", "live-recall", "续聊题同时依赖压缩前摘要和压缩后修订，问题不包含答案", ACCOUNT),
    Scenario("D03", "private-data", "明文、隐藏、遮盖、加密、签名与服务端 ID 原值及引用可恢复"),
    Scenario("D03", "private-boundary", "私有字段访问受限，目标仅使用受支持的数据"),
    Scenario("D04", "tool-relationships", "名称、ID、参数、分段输出、结果、错误、取消、待完成与批准的关联和顺序一致"),
    Scenario("D04", "no-replay", "历史调用不重跑且历史批准不授予当前权限"),
    Scenario("D04", "background-task-continuity", "可恢复后台任务保持关联并用原 ID 继续", ACCOUNT),
    Scenario("D05", "file-and-media-assets", "文档、图片、音频、本地文件引用与校验和一致"),
    Scenario("D05", "reference-and-access", "移动文件、失效外链、外部依赖及访问范围可复查"),
    Scenario("D05", "diff-and-checkpoint", "差异和文件检查点在隔离工作区恢复"),
    Scenario("D06", "branch-topology", "编辑、重试、分叉、父子会话、子代理结果及节点连接一致"),
    Scenario("D06", "branch-resume", "切换后用同一分支标识分别在目标和原会话续聊", ACCOUNT),
    Scenario("D07", "native-session-id", "目标回执 ID 等于目标存储读取的 ID", RUNTIME, FORWARD),
    Scenario("D07", "metadata", "源会话、消息和工具 ID 映射、时间戳、标题、项目、模型、标签、索引和归档状态可核对"),
    Scenario("D08", "captured-record", "合成来源的原生文件或捕获结果与存档一致", RUNTIME, FORWARD),
    Scenario("D08", "unknown-events", "未知值、扩展事件、关联文件及一致 SQLite 快照可用原生读取器恢复", RUNTIME),
    Scenario("R04", "return-id-and-delta", "B 新增正文和压缩点经 return 回到原 ID，旧历史、位置和新增记录一致", RUNTIME, RETURN),
    Scenario("R04", "return-replay", "同一回执重复回迁，不增加第二份增量", RUNTIME, RETURN),
    Scenario("R04", "reopen-and-continue-origin", "冷启动打开原 ID，续聊同时引用 A 原事实和 B 新事实", ACCOUNT),
    Scenario("R05", "target-unchanged", "回迁前后 B 原生内容一致", RUNTIME, RETURN),
    Scenario("R05", "restore-target", "从留存资料恢复 B 专属数据并从 B 原生入口打开", RUNTIME),
    Scenario("D09", "new-target-nontext", "回迁覆盖 B 新增的角色、压缩、私有字段、工具、资产、分支、元数据及状态编辑"),
    Scenario("R06", "source-and-workspace", "迁出前后原 A 的文件、资产和工作区一致，回迁只改所指原 ID"),
    Scenario("R06", "select-by-id", "仅依 ID 定位命中的项目和会话"),
    Scenario("R06", "select-by-file", "显式指定文件或项目，读取同一原生 ID"),
    Scenario("R06", "same-name-projects", "同名项目中 ID、快照及回迁不串写"),
    Scenario("R06", "moved-project", "移动路径后按显式工作区或 ID 定位"),
    Scenario("R06", "missing-project", "缺必需的项目字段时给出具体错误"),
    Scenario("R06", "missing-target-model", "目标需要模型但未指定时明确失败，无半成品会话"),
    Scenario("R04", "origin-untouched", "原 A 未变时，按正确顺序附加 B 的新增记录"),
    Scenario("R04", "origin-appended", "原 A 多出合法记录时，按规则合并或明确拒绝并保留原记录"),
    Scenario("R04", "conflicting-edits", "A/B 同时修改历史时，报告差异并保护两个会话"),
    Scenario("R04", "no-target-delta", "B 无新增时 return 明确报告，A 和 B 原生历史及 ID 不变", RUNTIME, RETURN),
    Scenario("R06", "corrupt-input", "输入损坏显式失败，现有 A/B 可读"),
    Scenario("R06", "tampered-snapshot", "定位快照差异并拒绝写回"),
    Scenario("R06", "wrong-id", "不匹配的 ID 不产生回迁写入"),
    Scenario("R06", "missing-asset", "明确指出缺失关联资产，已有内容仍可读"),
    Scenario("R06", "active-source-write", "读取活动源时得到一致快照或可重试失败"),
    Scenario("R06", "concurrent-transfer", "并行目标写入后无半成品和重复"),
    Scenario("R06", "interruption", "写入进程中断后保留现有历史"),
    Scenario("R06", "partial-target-retry", "只恢复缺失的目标写入，已提交部分可识别"),
    Scenario("R07", "legacy-native", "读取旧版原生日志、数据库并按原 ID 重开及再迁", RUNTIME),
    Scenario("R07", "legacy-receipt", "用旧回执的投影与前缀语义验收回迁"),
    Scenario("R07", "mixed-native", "混合新旧格式可读取和再次迁出"),
    Scenario("R07", "future-fields", "新增字段保留原始值，目标不可用字段显式列出"),
    Scenario("R06", "credential-exclusion", "合成会话之外的凭证、全局账户和全局批准不进入投影、回执或可分享日志"),
)

OPENCODE_QUEUE_CHECK = Scenario("R04", "return-queued", "正文和压缩点只入队一次，绑定原 OpenCode ID，已落盘的历史保持原样", RUNTIME, RETURN)
OPENCODE_CONSUME_CHECK = Scenario("R04", "consume-return-queue", "原生客户端续聊时将队列的正文和压缩摘要送入模型上下文，再次读取原 ID 时已持久化", ACCOUNT)
KIMI_TARGET_CHECK = Scenario("D02", "kimi-native-target-compaction", "核对 Kimi wire 中两个原生压缩事件的顺序、摘要和计数，并检查消息未重复且没有占位气泡", RUNTIME, FORWARD)

DESKTOP_DIRECTION = (
    Scenario("R08", "open-migrated-id", "从桌面列表或原生入口打开迁入 ID", DESKTOP),
    Scenario("R08", "paginate-and-checkpoint", "向前分页并查看摘要、边界及更正内容", DESKTOP),
    Scenario("R08", "continue-and-reopen", "真实续聊后关闭重开并验证同一 ID 历史", DESKTOP),
)

KIMI_DESKTOP_CHECK = Scenario("R08", "kimi-no-fake-bubble", "压缩事件在正确位置，不生成假用户气泡", DESKTOP)

# (case, pytest node ID). Fixture evidence is shared across all directions only
# where the check explicitly exercises a common service, not client behavior.
UNIT = (
    (Scenario("R07", "codex-snapshot-v1", "旧版 Codex 快照沿用原投影并可提取增量"), "test_snapshot_compat.py::SnapshotCompatibilityTests::test_codex_pre_merge_snapshot_keeps_original_projection_and_supports_delta"),
    (Scenario("R07", "codex-current-return-context", "新版 Codex 写回时区分运行时上下文和真实的新消息"), "test_snapshot_compat.py::SnapshotCompatibilityTests::test_codex_return_accepts_runtime_context_but_detects_conflicting_text"),
    (Scenario("D08", "archive-opaque-and-tamper", "Codex 合成归档保留不透明和非文本事件并拒绝篡改"), "test_snapshot_compat.py::SnapshotCompatibilityTests::test_archive_keeps_opaque_and_non_text_events_and_rejects_tampering"),
    (Scenario("D05", "claude-owned-assets", "Claude 源快照逐字节保留同会话子任务和文件历史，并拒绝篡改、缺失及越界路径"), "test_claude_owned_assets.py::test_owned_assets_are_archived_and_verified"),
    (Scenario("R06", "claude-desktop-index", "通过 Desktop Code 的 local_ ID 或索引文件迁出，增量写回底层原 UUID，桌面索引保持原样"), "test_claude_owned_assets.py::test_desktop_code_index_roundtrip"),
    (Scenario("D02", "kimi-native-compaction", "Kimi 原生压缩点在源位置，续聊历史包含必要摘要"), "test_kimi_session.py::KimiCompactionImportTests::test_import_writes_native_checkpoint_at_source_position"),
    (Scenario("D02", "kimi-empty-compaction", "空摘要有边界且保留历史"), "test_kimi_session.py::KimiCompactionImportTests::test_empty_summary_marks_boundary_without_dropping_history"),
    (Scenario("R07", "kimi-legacy-compaction", "旧 Kimi 假消息修复后重复导入 ID 稳定"), "test_kimi_session.py::KimiCompactionImportTests::test_repeat_import_of_legacy_fake_bubble_gets_stable_repaired_id"),
    (Scenario("D02", "grok-native-compaction", "从原生 checkpoint 解析摘要，无需 MindCore 元数据"), "test_grok_session.py::GrokSessionTests::test_native_checkpoint_is_portable_without_mindcore_metadata"),
    (Scenario("D02", "grok-empty-compaction", "Grok 空摘要不丢弃原模型历史"), "test_grok_session.py::GrokSessionTests::test_empty_checkpoint_keeps_previous_model_history"),
    (Scenario("R06", "grok-windows-rename", "Grok 目录短时被 Windows 占用后原子提交，持久化正文一致"), "test_grok_session.py::GrokSessionTests::test_import_retries_transient_windows_rename_denial"),
    (Scenario("R04", "grok-original-id-return", "Grok 保留原生事件和检查点，写回正文，重复回迁保持原 ID"), "test_grok_session.py::GrokSessionTests::test_return_rows_preserves_unknown_updates_and_checkpoints"),
    (Scenario("R04", "grok-return-checkpoint", "Grok 将回迁压缩点写入原生检查点及模型历史"), "test_grok_session.py::GrokSessionTests::test_return_compaction_creates_native_checkpoint_and_resets_model_history"),
    (Scenario("R04", "agy-original-id-return", "Antigravity 保留旧 SQLite 行、未知步骤和同一原 ID；已编辑的原会话拒绝写回"), "test_agy_session.py"),
    (Scenario("R07", "gemini-json-and-jsonl", "Gemini 旧 JSON、新 JSONL、重排、改写、保存点和稳定导入 ID"), "test_gemini_session.py"),
    (Scenario("R04", "gemini-original-id-return", "Gemini JSONL 原 ID 写回，保留旧字节和未知记录，重复回迁幂等"), "test_gemini_session.py::GeminiSessionTests::test_return_preserves_original_bytes_id_and_unknown_metadata"),
    (Scenario("D02", "gemini-native-resume", "Gemini CLI 回环续聊在模型请求中保留一次压缩摘要，并按原 ID 保存新回答"), "test_gemini_native.py"),
    (Scenario("R09", "gemini-native-mcp-reconnect", "Gemini ACP 任务经独立 MCP 进程收件、确认、按原执行方 ID 续接并唤起原调用方"), "test_gemini_native.py"),
    (Scenario("R09", "mcp-stdio-restart", "重启 stdio，查询已派发任务与断开后完成的回传，重复确认及错调用方拒绝"), "test_mcp_reconnect.py::test_stdio_restart_delivers_and_ack_is_idempotent"),
    (Scenario("R09", "mcp-stdio-dispatch-and-resume", "通过 stdio 派发，服务进程退出后 worker 完成并交付，再次派发复用同一 ID（替身 CLI）"), "test_mcp_reconnect.py::test_stdio_dispatch_outlives_client_and_resumes_native_id"),
    (Scenario("R09", "mcp-routes", "stdio agents 列出全部注册路由"), "test_mcp_reconnect.py::test_runner_routes_include_all_native_aliases"),
    (Scenario("R09", "mcp-resume-dispatch", "断线后续接分派复用原执行方及会话 ID（替身运行时）"), "test_mcp_reconnect.py::test_resume_dispatch_keeps_executor_and_native_session_id"),
    (Scenario("R09", "mcp-wake-caller", "专属调用方路由与同一调用方 ID 唤起（替身运行时）"), "test_mcp_reconnect.py::test_wake_uses_configured_caller_native_id_and_isolated_route"),
    (Scenario("R09", "mcp-cancel-failure-retry", "取消、唤起失败、重试和重复执行终态保持（替身运行时）"), "test_mcp_reconnect.py::test_cancel_and_failed_wake_retry_are_bounded_and_idempotent"),
    (Scenario("R10", "release-files", "README 的验收入口和 PNG 标志可用"), "test_acceptance.py::test_release_files"),
    (Scenario("R10", "matrix-contract", "注册表、方向、要求、状态和报告规则保持一致"), "test_acceptance.py"),
)


def direction_block(source, scenario, return_sources):
    if scenario.requirement in {"R04", "R05", "D09"} and source not in return_sources:
        return f"{source} 缺少写回原会话的入口"
    return ""

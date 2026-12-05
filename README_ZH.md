<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="AgyHands Logo" />
</p>

<h1 align="center">AgyHands</h1>

<p align="center">
  <strong>Antigravity 为大脑，本机 Codex CLI 与 Claude Code 为双手。</strong><br/>
  零依赖 Antigravity 官方 stdio MCP 插件：支持 Codex / Claude 双引擎协同、多账号额度自动切换、百项混合并发与统一共享验收。
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong>
</p>

<p align="center">
  <a href="https://github.com/Cui-Owen/AgyHands/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/Cui-Owen/AgyHands/ci.yml?style=for-the-badge&label=CI" alt="CI Status" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Zero%20Dependencies-Stdlib%20Only-10B981?style=for-the-badge" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/License-MIT-F59E0B?style=for-the-badge" alt="MIT License" />
</p>

<p align="center">
  <img src="docs/images/hero-overview.png" width="100%" alt="AgyHands 架构总览：Antigravity 大脑编排、多账号额度故障转移池与混合并发共享验收" />
</p>

---

**AgyHands** 将任务拆解、编排决策和沟通体验留在 **Antigravity**，把重度代码实现、批量并发改动与独立只读审查直接交给本机已登录的 **Codex CLI** 与 **Claude Code CLI** 订阅执行：

- **100% 官方原生协议，零反代零魔改**：Codex 走常驻官方 `codex app-server` JSON-RPC 通道；Claude Code 走官方无头 `claude -p --output-format json`。不搭 API 反代、不抓私有凭证、不改客户端。
- **多账号额度耗尽自动切换（`CODEX_HOME` / `CLAUDE_CONFIG_DIR`）**：支持配置多个官方账号目录。遇到 `429` / `usage limit` 时自动解析冷却时长、冻结耗尽账号，并在**尚未发生写操作**的前提下自动切换至下一个健康账号无缝重试；若中途已发生修改则安全冷却不重复落盘，后续任务直接走备用账号。
- **Codex + Claude 混合并发批处理**：单次 `worker_run_batch` 最多同时派发 **100** 个子任务，支持同一批次内混排后端（例如 Codex 并行重构模块 A/B，Claude Code 同步以 `reviewer` 角色独立只读审查），全部完成后宿主机仅运行**一次共享 `verify_cmd`**。
- **Claude 子进程瘦身隔离**：默认启用 `--strict-mcp-config --no-chrome`，防止子进程递归拉起 MCP 服务与上下文膨胀，冷启动实测仅约 2.5 秒。
- **原生可视化统计面板（MCP App · SEP-1865）与用量节省账本**：内置单文件交互式看板（`worker_open_dashboard`），可直接从 Antigravity **右侧辅助栏（`+` 菜单）**、**左侧全局导航栏**或**对话内联**打开。自动记录每次外包任务的真实耗时、轮次与外部 Token 到 `~/.agy-hands/usage_ledger.jsonl`，动态估算替 Antigravity 节省的推理轮次与输入 Token，并支持面板内一键清冷却与切换跨引擎兜底。
- **零第三方依赖 + 严格显式触发**：运行期纯 Python 3.11+ 标准库 + 预打包单文件 `ui/dashboard.html`，自带保守型 Antigravity 路由规则（`rules/AGENTS.md`，默认绝不私自调用，仅在你明确点名 Codex / Claude / AgyHands 时触发，避免误改与额度浪费）以及配套命令行工具 `agy-hands`。

---

## 让 AI Agent 一键安装（最快）

直接把下面这段话发给 **Antigravity**：

```text
请帮我安装并验证 https://github.com/Cui-Owen/AgyHands：
1. 运行安装脚本将其部署到 ~/.gemini/config/plugins/agy-hands（自动生成 timeoutSeconds=600 的 mcp_config.json 与 agy-hands CLI）。
2. 运行 agy-hands doctor 与内置单元测试，确认 Python 3.11+、Codex CLI 与 Claude Code CLI 状态。
3. 询问我是否需要添加额外的 Codex / Claude 账号用于额度自动切换，然后引导我在 Plugins 页面启用 AgyHands。
4. 启用后帮我执行一次 worker_pool_status 与只读 worker_run_task 连通性验证。
```

<details>
<summary><strong>AI Agent 自动安装协议</strong></summary>

1. 运行一键安装脚本：
   ```bash
   curl -fsSL https://raw.githubusercontent.com/Cui-Owen/AgyHands/main/install.sh | bash -s -- --with-agents
   ```
   本地源码目录安装：
   ```bash
   bash install.sh --from-local . --with-agents
   ```
2. 执行环境体检与单测：
   ```bash
   ~/.local/bin/agy-hands doctor
   ```
3. 通过 `[AgyHands](customization://agy-hands)` 引导用户在 **Customizations / Plugins** 页面启用插件。
4. 启用后调用 `worker_pool_status` 与只读 `worker_run_task` 汇报连通结果。

</details>

---

## 3 分钟手动上手

### 环境前置

1. **Python 3.11+**（仅用标准库 `tomllib`，无需 `pip install`）。
2. 至少安装并登录以下官方 CLI 之一：
   - **Codex CLI**（已执行 `codex login`，支持 `codex app-server`）；
   - **Claude Code CLI**（已执行 `claude auth login`，支持 Claude Pro / Max 订阅或 API Key）。
3. **Antigravity**（支持 `~/.gemini/config/plugins/` 本地插件）。

### 1. 一键安装（macOS / Linux）

```bash
curl -fsSL https://raw.githubusercontent.com/Cui-Owen/AgyHands/main/install.sh | bash -s -- --with-agents
```

安装脚本会自动完成：
- 克隆仓库到 `~/.gemini/config/plugins/agy-hands`；
- 自动查找 Python 3.11+（避开 macOS 自带的 3.9）并生成 `mcp_config.json`（`timeoutSeconds: 600`）；
- 安装命令行工具 `~/.local/bin/agy-hands`；
- 复制统一的 `worker` / `explorer` / `reviewer` 角色模板到 `~/.agy-hands/agents/`；
- 自动运行单元测试与 `agy-hands doctor` 环境诊断。

### 2. 接入第二个 Codex（或 Claude）账号实现额度切换

每个账号使用官方独立的 `CODEX_HOME`（或 `CLAUDE_CONFIG_DIR`）目录，通过官方浏览器 OAuth 登录，安全合规：

```bash
# 登录第二个 Codex 账号并自动注册到 ~/.agy-hands/settings.json
agy-hands login-codex team-b --label "Codex Team B"

# 可选：接入第二个 Claude Code 账号
agy-hands login-claude claude-work --label "Claude Work"
```

### 3. 真机校验并在 Antigravity 启用

```bash
agy-hands doctor
agy-hands test --backend both
```

随后打开 Antigravity 的 **Customizations / Plugins** 页面，找到 **AgyHands** 并启用即可生效。

<p align="center">
  <img src="docs/images/workflow-failover.png" width="100%" alt="agy-hands CLI 诊断、双引擎真机测试与 Antigravity 自动额度切换工作流" />
</p>

---

## 原生可视化统计面板（Antigravity MCP App）

AgyHands 内置基于 `@modelcontextprotocol/ext-apps` 打包的单文件 **MCP App**（`ui://agy-hands/dashboard.html`，零外链请求，自动适配 Antigravity 亮/暗主题）。随时可从 **右侧栏 `+` 菜单 → AgyHands**、**左侧全局导航栏** 或对话中直接唤起：

- **AGY 用量节省总览**：展示累计外包任务数、替 Antigravity 挡掉的推理轮次、估算节省的输入 Token 与节省比例（支持实时切换基准上下文 $C_0$：`20k` / `40k` / `80k` / `120k`）以及额度自动切换挽救次数。
- **双引擎账号池控制台与角色矩阵**：实时显示 Codex / Claude 各账号的 `READY` 与 `COOLDOWN` 倒计时，支持一键 **Reset Cooldowns** 与 **Cross-backend fallback** 开关，并列出各角色生效的模型与 `effort`。
- **趋势图表与执行账本**：纯内联 SVG 每日外包堆叠柱状图 + 双引擎占比环形图，下方附带可按引擎筛选的任务明细流水表。

<p align="center">
  <img src="docs/images/dashboard-preview.png" width="100%" alt="AgyHands 原生 MCP App 可视化仪表盘：AGY 节省总览、双引擎账号池、内联 SVG 图表与执行账本" />
</p>

---

## 多账号与双引擎配置（`~/.agy-hands/settings.json`）

用户自定义配置写在 `~/.agy-hands/settings.json` 中，优先于仓库默认配置，更新插件时不会被覆盖：

```json
{
  "default_backend": "auto",
  "auto_order": ["codex", "claude"],
  "cross_backend_fallback": true,
  "defaults_from": "worker",
  "codex": {
    "cooldown_seconds": 1800,
    "failover_on_quota": true,
    "accounts": [
      { "id": "team-a", "label": "Codex Team A", "codex_home": "~/.codex" },
      { "id": "team-b", "label": "Codex Team B", "codex_home": "~/.codex-accounts/team-b" }
    ]
  },
  "claude": {
    "strict_mcp_config": true,
    "no_chrome": true,
    "cooldown_seconds": 1800,
    "failover_on_quota": true,
    "accounts": [
      { "id": "pro-main", "label": "Claude Pro", "config_dir": "~/.claude" }
    ]
  }
}
```

### 安全额度故障转移机制

1. **常驻进程池按账号隔离**：每个 `CODEX_HOME` 独立维护常驻 `codex app-server` 实例，严格按 `(threadId, turnId)` 路由消息，互不串线。
2. **精准限额识别与冷却持久化**：自动识别 `429`、`usage limit`、`rate_limit`、`insufficient_quota` 及 Claude 5 小时/周限额提示，自动提取 `"try again in 15 minutes"` 或 ISO 时间戳作为冷却时长，持久化保存在 `~/.agy-hands/pool_state.json`。
3. **写操作安全防护**：
   - 若限额触发在**任何文件/命令工具执行之前**（零副作用），当次任务自动切换至备用账号完成并在回执中记录 `failover_events`。
   - 若限额发生在中途修改文件之后，则仅冻结耗尽账号供后续任务切换，**绝不盲目重放写操作**。
4. **跨后端兜底**：当 `backend="auto"` 或开启 `cross_backend_fallback: true` 时，主后端全部账号进入冷却后可自动切至另一后端（例如 Codex 切至 Claude Code）。
5. **会话粘性**：传入 `session_id` 追改时，自动路由回该会话所属的 `(backend, account)` 并加并发互斥锁。

---

## MCP 工具速查

| 工具名 | 作用 | 核心参数 |
| --- | --- | --- |
| `worker_run_task` | 向 `auto` / `codex` / `claude` 派发单任务 | `workspace`, `task`, `backend`, `account`, `agent`, `sandbox`, `files_hint`, `verify_cmd`, `session_id`, `model`, `reasoning_effort`, `speed`, `background` |
| `worker_run_batch` | 并发执行 1–100 个子任务（支持混排 Codex 与 Claude） | `workspace`, `tasks[]`, `verify_cmd`, `max_concurrency`, `timeout_seconds`, `background`, `include_git` |
| `worker_get_result` | 服务端阻塞等待（最长 560 秒）、取详情或恢复工作区任务 | `run_id`, `task_id`（`"task"` / 子项 id / `"@batch"`）, `brief`, `wait_seconds`, 或单传 `workspace` |
| `worker_pool_status` | 查看双引擎 CLI 状态、账号冷却剩余时间、切换记录或手动解冻 | `reset_cooldown`, `backend`, `account` |
| `worker_open_dashboard` | 打开原生交互式 MCP App 可视化统计与账号池控制台（支持侧边栏/全屏/内联） | `days`, `baseline_ctx_k`, `backend` |

### 统一三角色模板（`examples/agents/*.toml`）

按顺序查找 `~/.agy-hands/agents/<agent>.toml` → `~/.codex/agents/<agent>.toml` → 插件内置模板，Codex 与 Claude 共用同一套角色定义：

- `worker`（`workspace-write` + `medium`）：常规功能实现、缺陷修复与定向验证。
- `explorer`（`read-only` + `low`）：只读源码检索与一手资料调研。
- `reviewer`（`read-only` + `medium`）：无会话历史独立评审（非常适合让 Codex 写代码、Claude 做评审）。

---

## CLI 常用命令

```bash
agy-hands doctor                           # 全面检查 Python、Codex/Claude CLI、账号与 MCP 配置
agy-hands stats [--days 30] [--baseline-k 40] # 查看 AGY 用量节省统计与最近任务账本
agy-hands accounts                         # 查看多账号池状态与冷却倒计时
agy-hands login-codex <id> [--label ...]   # 官方登录独立 CODEX_HOME 账号并自动注册
agy-hands login-claude <id> [--label ...]  # 官方登录独立 CLAUDE_CONFIG_DIR 账号并自动注册
agy-hands reset-cooldown [--backend ...]   # 手动清除冷却状态
agy-hands test --backend both              # 对 Codex 与 Claude 执行真机只读连通测试
```

---

## 本地单元测试

```bash
python3 -m unittest discover -s tests -v
```

全部测试仅依赖 Python 标准库 `unittest`，内置模拟 `codex app-server` 与 `claude` CLI 桩程序，无需消耗外部额度即可验证完整故障转移与混合并发逻辑。

---

## 致谢与协议

- 常驻 `codex app-server` JSON-RPC 传输与 MCP 批处理回执设计参考并衍生自 MIT 协议开源项目 [juvnox/codex-worker-mcp](https://github.com/juvnox/codex-worker-mcp)。
- 本项目采用 [MIT License](LICENSE) 开源。

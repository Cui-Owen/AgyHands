<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="AgyHands Logo" />
</p>

<h1 align="center">AgyHands</h1>

<p align="center">
  <strong>Antigravity as the Brain. Local Codex CLI &amp; Claude Code as the Hands.</strong><br/>
  Zero-dependency Antigravity stdio MCP plugin with multi-account quota failover, mixed parallel batches, and single shared verification.
</p>

<p align="center">
  <strong>English</strong> · <a href="README_ZH.md">简体中文</a>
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
  <img src="docs/images/hero-overview.png" width="100%" alt="AgyHands Architecture Overview: Antigravity Brain, Multi-Account Quota Failover Pool, and Mixed-Engine Batch Verification" />
</p>

---

**AgyHands** keeps planning, orchestration, and user dialogue inside **Antigravity**, while delegating deep implementation, independent audits, and parallel subtasks to your own locally authenticated **Codex CLI** and **Claude Code CLI** subscriptions—purely over official protocols:

- **100% Official Transport — Zero Reverse Proxies**: Talks to Codex over its native resident `codex app-server` JSON-RPC channel and to Claude Code over official headless `claude -p --output-format json`. Never touches client internals, never scrapes third-party credentials, never requires API proxies.
- **Multi-Account Quota Failover (`CODEX_HOME` & `CLAUDE_CONFIG_DIR`)**: Register two or more official Codex / Claude accounts. When an account hits a `429` / usage limit, AgyHands parses the reset window, cools down that account, and **transparently retries on the next healthy account** if zero mutating tool calls occurred (if edits already began, it cools down the exhausted account safely without double-applying writes).
- **Mixed-Engine Parallel Batches**: Dispatch up to **100** concurrent subtasks in a single `worker_run_batch` call—e.g. Codex refactors modules A & B while Claude Code runs a fresh read-only `reviewer` audit—followed by **one shared `verify_cmd`** run on the host after all subtasks succeed.
- **Lean & Fast Claude Execution**: Automatically passes `--strict-mcp-config --no-chrome` to Claude Code worker subprocesses so workers do not recursively spawn MCP servers or bloat prompt caches (cutting cold read-only context overhead dramatically).
- **Native Visual Dashboard (MCP App · SEP-1865) & Savings Ledger**: Built-in interactive dashboard (`worker_open_dashboard`) available directly in Antigravity's **Side Pane (`+` menu)**, **Global Sidebar**, and **Inline Chat**. Automatically logs every offloaded run to `~/.agy-hands/usage_ledger.jsonl`, tracks Codex/Claude real token & turn usage, estimates Antigravity turns & input tokens saved against configurable $C_0$, and lets you inspect or reset account cooldowns with one click.
- **Zero Third-Party Dependencies & Explicit-Only Routing**: Pure Python 3.11+ standard library (`tomllib`, `concurrent.futures`, `unittest`) with a prebuilt single-file HTML dashboard (`ui/dashboard.html`), bundled with strict explicit-only Antigravity routing rules (`rules/AGENTS.md`—never burns your Codex/Claude quota unless you explicitly request it) and a companion CLI (`agy-hands`).

---

## Install with an AI Agent (Fastest)

Paste this prompt into **Antigravity** and let it install and verify everything for you:

```text
Install and verify https://github.com/Cui-Owen/AgyHands for me:
1. Run its installer into ~/.gemini/config/plugins/agy-hands (generating mcp_config.json with timeoutSeconds=600 and the agy-hands CLI).
2. Run `agy-hands doctor` and the unit test suite to verify Python 3.11+, Codex CLI, and Claude Code CLI.
3. Ask whether I want to register an additional Codex or Claude account for automatic quota failover, then guide me to enable AgyHands on the Plugins page.
4. Once enabled, run a read-only `worker_pool_status` and `worker_run_task` check.
```

<details>
<summary><strong>Instructions for AI Agents (Auto-Install Protocol)</strong></summary>

1. Run the installer:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/Cui-Owen/AgyHands/main/install.sh | bash -s -- --with-agents
   ```
   Or from a local clone:
   ```bash
   bash install.sh --from-local . --with-agents
   ```
2. Verify environment readiness and unit tests:
   ```bash
   ~/.local/bin/agy-hands doctor
   ```
3. Guide the user to open **Customizations / Plugins** (`[AgyHands](customization://agy-hands)`) and toggle **AgyHands** on.
4. Once enabled, verify live connectivity with `worker_pool_status` and a read-only `worker_run_task`.

</details>

---

## 3-Minute Manual Quick Start

### Prerequisites

1. **Python 3.11+** (uses stdlib `tomllib`; no `pip install` needed).
2. At least one locally logged-in official CLI:
   - **Codex CLI** (`codex login`, supporting `codex app-server`), and/or
   - **Claude Code CLI** (`claude auth login`, Pro / Max subscription or API key).
3. **Antigravity** with local plugin loading (`~/.gemini/config/plugins/`).

### 1. One-Line Install (macOS / Linux)

```bash
curl -fsSL https://raw.githubusercontent.com/Cui-Owen/AgyHands/main/install.sh | bash -s -- --with-agents
```

This automatically:
- Clones `AgyHands` into `~/.gemini/config/plugins/agy-hands`;
- Detects Python 3.11+ (avoiding macOS system Python 3.9) and generates `mcp_config.json` with `timeoutSeconds: 600`;
- Installs the `agy-hands` companion CLI into `~/.local/bin/agy-hands`;
- Copies unified `worker` / `explorer` / `reviewer` TOML profiles into `~/.agy-hands/agents/`;
- Runs the built-in `unittest` suite and `agy-hands doctor`.

### 2. Add a Second Codex (or Claude) Account for Automatic Quota Failover

Each account lives in its own isolated official `CODEX_HOME` (or `CLAUDE_CONFIG_DIR`)—no token hacks, 100% official OAuth:

```bash
# Log in a second Codex account and auto-register it in ~/.agy-hands/settings.json
agy-hands login-codex team-b --label "Codex Team B"

# Optional: register a second Claude Code account as well
agy-hands login-claude claude-work --label "Claude Work"
```

### 3. Verify & Enable in Antigravity

```bash
agy-hands doctor
agy-hands test --backend both
```

Then open Antigravity **Customizations / Plugins** and enable **AgyHands**.

<p align="center">
  <img src="docs/images/workflow-failover.png" width="100%" alt="agy-hands CLI Doctor, Dual-Backend Test, and Antigravity Automatic Quota Failover Workflow" />
</p>

---

## Visual Analytics Dashboard (Native Antigravity MCP App)

AgyHands ships a self-contained **MCP App** (`ui://agy-hands/dashboard.html`) powered by `@modelcontextprotocol/ext-apps` (zero external network/CDN calls, automatic light/dark host theming). Open it anytime from Antigravity's **Side Pane (`+` menu → AgyHands)**, the **left Sidebar**, or by asking *"open the AgyHands dashboard"*:

- **AGY Savings KPIs**: Offloaded tasks, estimated Antigravity Brain turns avoided, estimated input tokens saved (with live $C_0$ baseline selector: `20k` / `40k` / `80k` / `120k`), and quota failovers rescued.
- **Live Dual-Engine Pool & Role Matrix**: Real-time `READY` / `COOLDOWN` countdowns, one-click **Reset Cooldowns**, live **Cross-Backend Fallback** toggle, and active `worker` / `explorer` / `reviewer` model & effort mappings.
- **Daily Offloads & Ledger**: Inline SVG stacked bar + backend split donut charts, plus a filterable execution ledger.

<p align="center">
  <img src="docs/images/dashboard-preview.png" width="100%" alt="AgyHands Native Antigravity MCP App Dashboard showing AGY Savings KPIs, Dual-Engine Pool, Inline SVG Charts, and Execution Ledger" />
</p>

---

## Multi-Account Configuration (`~/.agy-hands/settings.json`)

User settings in `~/.agy-hands/settings.json` override the plugin defaults and survive `git pull` updates cleanly:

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

### How Safe Quota Failover Works

1. **Isolated Resident Processes**: Each configured `CODEX_HOME` maintains its own resident `codex app-server` client with strict `(threadId, turnId)` event routing.
2. **Quota & Reset-Time Parsing**: Detects `429`, `usage limit`, `rate_limit`, `insufficient_quota`, and Claude's 5-hour / weekly limit messages; parses durations such as `"try again in 15 minutes"` or ISO timestamps into exact cooldown windows (persisted in `~/.agy-hands/pool_state.json`).
3. **Write-Safe Replay Guard**:
   - **Pre-mutation rejection** (`0` file/command tool items executed): automatically fails over to the next healthy account within the same tool call and records `failover_events` in the receipt.
   - **Mid-turn exhaustion after edits**: places the exhausted account in cooldown so all subsequent tasks route to the backup account, without blindly re-running partial writes.
4. **Cross-Backend Fallback**: When `backend="auto"` (or `cross_backend_fallback: true`), exhausting every account on the primary engine seamlessly rolls over to the secondary engine (e.g. Codex → Claude Code).
5. **Session Stickiness**: Follow-up calls passing `session_id` always route back to the owning `(backend, account)` with concurrency mutex protection.

---

## MCP Tools Reference

| Tool | Purpose | Key Arguments |
| --- | --- | --- |
| `worker_run_task` | Dispatch one task to `auto` / `codex` / `claude` | `workspace`, `task`, `backend`, `account`, `agent`, `sandbox`, `files_hint`, `verify_cmd`, `session_id`, `model`, `reasoning_effort`, `speed`, `background` |
| `worker_run_batch` | Run 1–100 independent subtasks concurrently (can mix Codex & Claude) | `workspace`, `tasks[]`, `verify_cmd`, `max_concurrency`, `timeout_seconds`, `background`, `include_git` |
| `worker_get_result` | Blocking wait (`wait_seconds <= 560`), full detail, or workspace recovery | `run_id`, `task_id` (`"task"` / subtask id / `"@batch"`), `brief`, `wait_seconds`, or `workspace` alone |
| `worker_pool_status` | Inspect CLI health, account cooldowns, failover log, or reset cooldowns | `reset_cooldown`, `backend`, `account` |
| `worker_open_dashboard` | Open the native interactive MCP App analytics & pool dashboard (Side Pane / Sidebar / Inline) | `days`, `baseline_ctx_k`, `backend` |

### Unified Role Profiles (`examples/agents/*.toml`)

AgyHands searches `~/.agy-hands/agents/<agent>.toml`, then `~/.codex/agents/<agent>.toml`, and finally built-in `examples/agents/<agent>.toml`:

- `worker` (`workspace-write`, `medium` effort): focused implementation, bug fixes, and targeted checks.
- `explorer` (`read-only`, `low` effort): fast codebase exploration and primary-source lookups.
- `reviewer` (`read-only`, `medium` effort): fresh, session-free independent code review (great on Claude while Codex implements!).

---

## Companion CLI Reference

```bash
agy-hands doctor                           # Check Python, Codex CLI, Claude CLI, accounts, MCP config
agy-hands stats [--days 30] [--baseline-k 40] # Print AGY savings & dual-engine ledger summary
agy-hands accounts                         # Show account pool readiness & active cooldown timers
agy-hands login-codex <id> [--label ...]   # Official OAuth login into isolated ~/.codex-accounts/<id>
agy-hands login-claude <id> [--label ...]  # Official OAuth login into isolated ~/.claude-accounts/<id>
agy-hands reset-cooldown [--backend ...]   # Clear cooldown timers manually
agy-hands test --backend both              # Run live read-only smoke tests on Codex & Claude
```

---

## Local Tests

```bash
python3 -m unittest discover -s tests -v
```

All tests use pure Python stdlib `unittest` with simulated Codex `app-server` and Claude CLI stubs (no external API calls required).

---

## Acknowledgements & License

- Architecture for the resident `codex app-server` JSON-RPC transport and MCP receipt/batching workflow builds upon the MIT-licensed [juvnox/codex-worker-mcp](https://github.com/juvnox/codex-worker-mcp).
- Licensed under the [MIT License](LICENSE).

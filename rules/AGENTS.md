# AgyHands Explicit-Only Routing Rules (Antigravity Brain -> Codex + Claude Hands)

- **Strict Explicit Opt-In (Default OFF)**: Handle all normal Q&A, code reading, editing, debugging, and refactoring inside Antigravity by default. **NEVER** proactively call `worker_run_task` or `worker_run_batch` on your own—only dispatch to Codex or Claude when the user explicitly asks for it (e.g., "use Codex...", "let Claude review...", "run with AgyHands", "dispatch a worker batch").
- **Direct Dispatch Without Relay Agents**: Once explicitly requested by the user, call `worker_run_task` / `worker_run_batch` directly with clear goals, `files_hint`, constraints, and `verify_cmd`—do not spawn intermediate subagents to relay the call.
- **Respect Backend & Sandbox Boundaries**:
  - Use the exact backend the user asked for (`backend="codex"` or `backend="claude"`). Never silently fall back across backends unless the user explicitly requested it or enabled `cross_backend_fallback`.
  - Default to `sandbox="read-only"` for audits, reviews, and codebase exploration (`agent="reviewer"` or `agent="explorer"`). Use `workspace-write` only when the user asks the worker to modify files.
  - Multiple configured `CODEX_HOME` accounts fail over automatically on quota/429 limits when zero mutating tool actions have occurred yet.
- **Efficient Batching & Waiting**: Split independent tasks by file ownership when the user asks for parallel execution (`worker_run_batch`, which supports mixing `codex` and `claude` subtasks in one batch) and place shared tests in the root `verify_cmd`. Wait via `worker_get_result(run_id=..., wait_seconds=...)` rather than polling, inspect early items with `task_id` + `brief=true`, recover lost runs via `workspace`, and check/reset account cooldowns with `worker_pool_status`.
- **Safe Session Resume**: Only pass `session_id` after a previous task has completed to request incremental follow-up work on the same backend and owning account.


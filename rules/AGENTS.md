# AgyHands Dual-Engine Routing Rules (Antigravity Brain -> Codex + Claude Hands)

- Keep quick localized edits, direct Q&A, and process diagnostics in the main Antigravity session. Dispatch deeper implementation, refactors, parallel batch work, and independent reviews directly via `worker_run_task` / `worker_run_batch` without spawning relay subagents.
- Provide clear goals, target/reference file paths (`files_hint`), hard constraints, and acceptance criteria (`verify_cmd`). Let the worker read the source directly.
- Choose the execution backend by task strength (or leave `backend="auto"`):
  - `backend="codex"` for heavy multi-file implementation, test-driven iteration, and fast parallel edits; multiple configured `CODEX_HOME` accounts fail over automatically on quota/429 limits when no writes have occurred yet.
  - `backend="claude"` for architecture analysis, careful refactoring, documentation synthesis, or cross-model independent review (`agent="reviewer"`).
- Split independent tasks by file ownership and dispatch them together via `worker_run_batch` (supports mixing `codex` and `claude` subtasks in the same batch). Put shared build/test commands in the batch root `verify_cmd` so verification runs once after all subtasks succeed.
- Wait with `worker_get_result(run_id=..., wait_seconds=...)` instead of polling; use `task_id` + `brief=true` to inspect an early subtask receipt, and omit `brief` for full output. Recover lost IDs via `worker_get_result(workspace=...)`. Use `worker_pool_status` to inspect account health or reset cooldowns.
- Only pass `session_id` after a previous task has finished to request incremental follow-up edits on the same backend and owning account.

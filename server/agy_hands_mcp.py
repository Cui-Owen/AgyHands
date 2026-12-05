#!/usr/bin/env python3
"""AgyHands stdio MCP Server: Antigravity Brain -> Codex (multi-account) + Claude Code Hands."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import uuid

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from __init__ import SERVER_NAME, VERSION  # noqa: E402
from claude_backend import run_claude_turn  # noqa: E402
from codex_backend import CODEX_POOL  # noqa: E402
from config import (  # noqa: E402
    BACKENDS,
    CONCRETE_BACKENDS,
    EFFORTS,
    SANDBOXES,
    SPEED_TIERS,
    diagnostic,
    find_claude_cli,
    find_codex_cli,
    load_settings,
    observe_git,
    resolve_execution_config,
    run_verify_cmd,
    validate_workspace,
)
from pool import AccountPool, is_quota_error, parse_retry_after_seconds  # noqa: E402

TOOL_SINGLE = "worker_run_task"
TOOL_BATCH = "worker_run_batch"
TOOL_GET_RESULT = "worker_get_result"
TOOL_POOL_STATUS = "worker_pool_status"

MAX_BATCH_TASKS = 100
MAX_REQUEST_SECONDS = 560  # Strictly below MCP timeoutSeconds=600
MAX_BATCH_LINE_CHARS = 180
MAX_STORED_RUNS = 32

STDOUT_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()
ACTIVE_SESSIONS: set[str] = set()
SESSION_OWNERS: dict[str, tuple[str, str]] = {}
JOBS: dict[str, dict] = {}
IN_FLIGHT: dict[bytes, str] = {}
FINISHED: list[str] = []

POOL = AccountPool()

TASK_COMMON_PROPS = {
    "task": {
        "type": "string",
        "minLength": 1,
        "maxLength": 12000,
        "description": "Clear goal, constraints, and acceptance criteria.",
    },
    "backend": {
        "type": "string",
        "enum": list(BACKENDS),
        "description": "Execution backend: 'auto' (default), 'codex', or 'claude'.",
    },
    "account": {
        "type": "string",
        "minLength": 1,
        "maxLength": 64,
        "description": "Preferred configured account id (e.g. 'team-a', 'team-b', 'pro-main').",
    },
    "allow_fallback": {
        "type": "boolean",
        "description": "Allow cross-backend fallback if all accounts on the chosen backend hit quota.",
    },
    "agent": {
        "type": "string",
        "minLength": 1,
        "maxLength": 64,
        "description": "Unified role profile name (default: 'worker'; built-ins: worker, explorer, reviewer).",
    },
    "sandbox": {
        "type": "string",
        "enum": list(SANDBOXES),
        "description": "Optional sandbox override: read-only, workspace-write, or danger-full-access.",
    },
    "files_hint": {
        "type": "array",
        "items": {"type": "string", "minLength": 1},
        "maxItems": 20,
        "description": "Relevant file paths to inspect or own.",
    },
    "verify_cmd": {
        "type": "string",
        "maxLength": 500,
        "description": "Trusted host verification command executed once after worker success.",
    },
    "session_id": {
        "type": "string",
        "minLength": 1,
        "maxLength": 128,
        "description": "Resume an existing completed worker session on its owning backend/account.",
    },
    "model": {
        "type": "string",
        "description": "Optional model override (Codex model ID or Claude alias/ID such as sonnet/opus).",
    },
    "reasoning_effort": {
        "type": "string",
        "enum": list(EFFORTS),
        "description": "Optional reasoning effort level.",
    },
    "speed": {
        "type": "string",
        "enum": list(SPEED_TIERS),
        "description": "Optional Codex service tier override (standard/fast/ultrafast).",
    },
    "timeout_seconds": {
        "type": "integer",
        "minimum": 30,
        "maximum": MAX_REQUEST_SECONDS,
        "description": f"Total time budget in seconds for worker + verification (default 300, max {MAX_REQUEST_SECONDS}).",
    },
}

RUN_OPTIONS = {
    "background": {
        "type": "boolean",
        "default": True,
        "description": "Default true: immediately return run_id; false blocks until completion.",
    },
    "include_git": {
        "type": "boolean",
        "description": "Collect workspace-wide git status after completion.",
    },
}

TOOL_SINGLE_DEF = {
    "name": TOOL_SINGLE,
    "description": "Dispatch one task to local Codex CLI (with multi-account quota failover) or Claude Code CLI. Returns a compact receipt; pass task_id='task' to worker_get_result for full output.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "workspace": {
                "type": "string",
                "minLength": 1,
                "description": "Absolute path to the target project root directory.",
            },
            **RUN_OPTIONS,
            **TASK_COMMON_PROPS,
        },
        "required": ["workspace", "task"],
        "additionalProperties": False,
    },
}

TOOL_BATCH_DEF = {
    "name": TOOL_BATCH,
    "description": "Run up to 100 independent subtasks concurrently across Codex and/or Claude Code. Root verify_cmd executes once after all subtasks succeed.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "workspace": {
                "type": "string",
                "minLength": 1,
                "description": "Absolute path to the target project root directory.",
            },
            "tasks": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_BATCH_TASKS,
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 64,
                            "description": "Unique short subtask label (cannot be '@batch').",
                        },
                        **TASK_COMMON_PROPS,
                    },
                    "required": ["task"],
                    "additionalProperties": False,
                },
                "description": "Independent subtasks to run in parallel (may mix codex and claude backends).",
            },
            **RUN_OPTIONS,
            "verify_cmd": TASK_COMMON_PROPS["verify_cmd"],
            "max_concurrency": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_BATCH_TASKS,
                "description": "Maximum concurrent subtasks (default: len(tasks)).",
            },
            "timeout_seconds": {
                "type": "integer",
                "minimum": 30,
                "maximum": MAX_REQUEST_SECONDS,
                "description": f"Shared batch deadline budget in seconds (default 480, max {MAX_REQUEST_SECONDS}).",
            },
        },
        "required": ["workspace", "tasks"],
        "additionalProperties": False,
    },
}

TOOL_GET_RESULT_DEF = {
    "name": TOOL_GET_RESULT,
    "description": "Wait for or retrieve a task/batch receipt, inspect full detail (task_id='task', subtask id, or '@batch'), or recover workspace runs.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "run_id": {"type": "string", "minLength": 1},
            "workspace": {
                "type": "string",
                "description": "Passed alone: recover active runs and last 3 completed runs for this workspace.",
            },
            "wait_seconds": {"type": "integer", "minimum": 0, "maximum": MAX_REQUEST_SECONDS},
            "brief": {
                "type": "boolean",
                "description": "Requires task_id: return a compact single-item receipt (even before batch ends).",
            },
            "task_id": {"type": "string", "minLength": 1, "description": "Subtask id to inspect."},
        },
        "additionalProperties": False,
    },
}

TOOL_POOL_STATUS_DEF = {
    "name": TOOL_POOL_STATUS,
    "description": "Inspect Codex and Claude CLI availability, multi-account pool health, active quota cooldowns, and recent failover events; optionally reset cooldowns.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "reset_cooldown": {
                "type": "boolean",
                "description": "If true, clear active quota cooldown(s) before returning pool status.",
            },
            "backend": {
                "type": "string",
                "enum": list(CONCRETE_BACKENDS),
                "description": "Optional backend scope for reset_cooldown.",
            },
            "account": {
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
                "description": "Optional account id scope for reset_cooldown.",
            },
        },
        "additionalProperties": False,
    },
}


def build_prompt(task: str, files_hint: list[str] | None) -> str:
    parts = [
        "Read relevant sections first, batch independent checks, and follow every acceptance criterion. "
        "If blocked, start your reply with [BLOCKED] and explain why."
    ]
    if files_hint:
        parts.append("Priority paths: " + ", ".join(files_hint))
    parts.append(task.strip())
    return "\n\n".join(parts)


def make_one_line(text: str | None, limit: int = MAX_BATCH_LINE_CHARS) -> str:
    clean = re.sub(r"\s+", " ", text or "").strip()
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _execute_codex_attempt(
    *,
    ws: Path,
    prompt: str,
    account: dict,
    exec_opts: dict,
    eff_sandbox: str,
    dev_instructions: str,
    session_id: str | None,
    eff_deadline: float,
    settings: dict,
) -> dict:
    codex_home = account.get("codex_home")
    cli = find_codex_cli(settings, codex_home=codex_home)
    if not cli:
        raise ValueError("Codex CLI not found (codex / codex.exe / codex.cmd)")

    rem = eff_deadline - time.monotonic()
    if rem <= 1:
        raise ValueError("shared deadline exhausted before starting Codex")

    srv = CODEX_POOL.get(
        cli,
        ws,
        codex_home=codex_home,
        account_id=account["id"],
        timeout=min(30, rem),
    )
    try:
        res = srv.run_turn(
            cwd=ws,
            prompt=prompt,
            model=exec_opts["model"],
            effort=exec_opts["effort"],
            service_tier=exec_opts["service_tier"],
            sandbox=eff_sandbox,
            developer_instructions=dev_instructions,
            thread_id=session_id,
            deadline=eff_deadline,
        )
        res["stderr_tail"] = srv.stderr_tail()
        return res
    except RuntimeError as exc:
        err_text = f"{exc}\n{srv.stderr_tail()}"
        return {
            "thread_id": session_id,
            "model": exec_opts["model"] or "unknown",
            "reasoning_effort": exec_opts["effort"] or "unknown",
            "sandbox": eff_sandbox,
            "cli_service_tier": exec_opts["service_tier"] or "unknown",
            "status": "failed",
            "error": str(exc),
            "error_text": str(exc),
            "quota_exceeded": is_quota_error(err_text),
            "mutated": False,
            "reply": "",
            "startup_ms": 0,
            "executor_ms": 0,
            "stderr_tail": srv.stderr_tail(),
        }


def _execute_claude_attempt(
    *,
    ws: Path,
    prompt: str,
    account: dict,
    exec_opts: dict,
    eff_sandbox: str,
    dev_instructions: str,
    session_id: str | None,
    eff_deadline: float,
    settings: dict,
) -> dict:
    cli = find_claude_cli(settings)
    if not cli:
        raise ValueError("Claude Code CLI not found (claude / claude.exe / claude.cmd)")
    sec = settings.get("claude") or {}
    return run_claude_turn(
        cli=cli,
        cwd=ws,
        prompt=prompt,
        sandbox=eff_sandbox,
        model=exec_opts["model"],
        effort=exec_opts["effort"],
        developer_instructions=dev_instructions,
        session_id=session_id,
        config_dir=account.get("config_dir"),
        strict_mcp_config=bool(sec.get("strict_mcp_config", True)),
        no_chrome=bool(sec.get("no_chrome", True)),
        deadline=eff_deadline,
    )


def run_task(
    workspace: str,
    task: str,
    backend: str | None = None,
    account: str | None = None,
    allow_fallback: bool | None = None,
    agent: str = "worker",
    sandbox: str | None = None,
    files_hint: list[str] | None = None,
    verify_cmd: str | None = None,
    session_id: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    speed: str | None = None,
    timeout_seconds: int = 300,
    include_git: bool = False,
    batch_verify: str | None = None,
    task_id: str | None = None,
    deadline: float | None = None,
    settings_override: dict | None = None,
) -> dict:
    started = time.monotonic()
    settings = settings_override if settings_override is not None else load_settings()
    req_backend = backend or settings.get("default_backend", "auto")

    receipt: dict = {
        "executor": "AgyHands",
        "backend": req_backend,
        "account": account or "auto",
        "agent": agent,
        "status": "failed",
        "verification_status": "unverified",
        "workspace": str(workspace),
        "sandbox": sandbox or "auto",
        "model": "unknown",
        "reasoning_effort": "unknown",
    }
    if task_id is not None:
        receipt["id"] = task_id

    locked_sid = None
    try:
        ws = validate_workspace(workspace)
        receipt["workspace"] = str(ws)

        if req_backend not in BACKENDS:
            raise ValueError("backend must be one of: " + ", ".join(BACKENDS))
        if not isinstance(task, str) or not 0 < len(task.strip()) <= 12000:
            raise ValueError("task must be a non-empty string of 1..12000 characters")
        if type(timeout_seconds) is not int or not 30 <= timeout_seconds <= MAX_REQUEST_SECONDS:
            raise ValueError(f"timeout_seconds must be an integer between 30 and {MAX_REQUEST_SECONDS}")

        eff_deadline = deadline if deadline is not None else (time.monotonic() + timeout_seconds)
        if eff_deadline - time.monotonic() <= 1:
            raise ValueError("shared deadline exhausted before starting worker")

        if files_hint is not None:
            if (
                not isinstance(files_hint, list)
                or len(files_hint) > 20
                or not all(isinstance(x, str) and x.strip() for x in files_hint)
            ):
                raise ValueError("files_hint must be a list of up to 20 non-empty strings")
            files_hint = [x.strip() for x in files_hint]
        if verify_cmd is not None:
            if not isinstance(verify_cmd, str) or len(verify_cmd.strip()) > 500:
                raise ValueError("verify_cmd must be a string <= 500 characters")
            verify_cmd = verify_cmd.strip() or None
        if session_id is not None:
            if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", session_id.strip()):
                raise ValueError("invalid session_id format")
            session_id = session_id.strip()

        preferred_account = account
        if session_id:
            with STATE_LOCK:
                if session_id in ACTIVE_SESSIONS:
                    raise ValueError(f"session conflict: session_id '{session_id}' is currently in use")
                ACTIVE_SESSIONS.add(session_id)
                locked_sid = session_id
                owner = SESSION_OWNERS.get(session_id)
                if owner:
                    owner_backend, owner_account = owner
                    if backend is None or backend == "auto":
                        req_backend = owner_backend
                    if preferred_account is None and req_backend == owner_backend:
                        preferred_account = owner_account

        all_candidates = POOL.build_candidates(
            requested_backend=req_backend,
            preferred_account=preferred_account,
            allow_fallback=allow_fallback,
            settings=settings,
        )
        if not all_candidates:
            raise ValueError(
                f"no available CLI found for backend='{req_backend}'. "
                "Install Codex CLI (`codex`) or Claude Code CLI (`claude`) and verify with `agy-hands doctor`."
            )

        healthy = [(b, acc) for b, acc, cd in all_candidates if cd is None]
        if not healthy:
            cd_summary = ", ".join(
                f"{b}:{acc['id']} ({cd['remaining_seconds']}s left)"
                for b, acc, cd in all_candidates
                if cd is not None
            )
            receipt["diagnostic"] = "quota_or_auth"
            raise ValueError(
                f"all candidate accounts are cooling down due to quota/rate limits: {cd_summary}. "
                "Wait for cooldown expiry or call worker_pool_status(reset_cooldown=true)."
            )

        prompt = build_prompt(task, files_hint)
        delegated_checks = list(dict.fromkeys(c for c in (verify_cmd, batch_verify) if c))
        if delegated_checks:
            prompt += "\nThe orchestrator runs these checks once automatically; do not duplicate them: " + " / ".join(
                delegated_checks
            )

        failover_events: list[dict] = []
        turn_res = None
        chosen_backend = None
        chosen_account = None

        for idx, (cur_backend, cur_account) in enumerate(healthy):
            rem = eff_deadline - time.monotonic()
            if rem <= 1:
                raise ValueError("shared deadline exhausted before starting worker")

            exec_opts, eff_speed, eff_sandbox, dev_instructions = resolve_execution_config(
                backend=cur_backend,
                agent_name=agent,
                sandbox=sandbox,
                model=model,
                effort=reasoning_effort,
                speed=speed,
                settings=settings,
                account=cur_account,
            )

            chosen_backend = cur_backend
            chosen_account = cur_account
            receipt["backend"] = cur_backend
            receipt["account"] = cur_account["id"]
            receipt["account_label"] = cur_account.get("label", cur_account["id"])
            receipt["executor"] = "Codex app-server" if cur_backend == "codex" else "Claude Code CLI"
            receipt["sandbox"] = eff_sandbox
            if cur_backend == "codex":
                receipt["requested_speed"] = eff_speed or "inherit"
            if session_id:
                receipt["resumed"] = True

            if cur_backend == "codex":
                turn_res = _execute_codex_attempt(
                    ws=ws,
                    prompt=prompt,
                    account=cur_account,
                    exec_opts=exec_opts,
                    eff_sandbox=eff_sandbox,
                    dev_instructions=dev_instructions,
                    session_id=session_id,
                    eff_deadline=eff_deadline,
                    settings=settings,
                )
            else:
                turn_res = _execute_claude_attempt(
                    ws=ws,
                    prompt=prompt,
                    account=cur_account,
                    exec_opts=exec_opts,
                    eff_sandbox=eff_sandbox,
                    dev_instructions=dev_instructions,
                    session_id=session_id,
                    eff_deadline=eff_deadline,
                    settings=settings,
                )

            if turn_res["status"] == "completed":
                break

            # Handle quota / rate-limit failover
            if turn_res.get("quota_exceeded"):
                sec = settings.get(cur_backend) or {}
                default_cd = int(sec.get("cooldown_seconds", 1800))
                err_text = turn_res.get("error_text") or str(turn_res.get("error") or "quota limit")
                retry_after = parse_retry_after_seconds(err_text, default_cd)
                POOL.mark_cooldown(cur_backend, cur_account["id"], err_text, retry_after)

                failover_allowed = bool(sec.get("failover_on_quota", True))
                has_next = idx + 1 < len(healthy)
                if failover_allowed and has_next and not session_id and not turn_res.get("mutated"):
                    next_backend, next_account = healthy[idx + 1]
                    ev = {
                        "from": f"{cur_backend}:{cur_account['id']}",
                        "to": f"{next_backend}:{next_account['id']}",
                        "reason": make_one_line(err_text, 120),
                        "cooldown_seconds": retry_after,
                    }
                    failover_events.append(ev)
                    POOL.record_failover(cur_backend, cur_account["id"], next_backend, next_account["id"], err_text)
                    continue
                if turn_res.get("mutated") and has_next:
                    next_backend, next_account = healthy[idx + 1]
                    turn_res["error_text"] = (
                        f"{err_text} (account {cur_backend}:{cur_account['id']} placed in {retry_after}s cooldown; "
                        f"partial tool actions already occurred so auto-replay was skipped—retry continuation on "
                        f"{next_backend}:{next_account['id']})"
                    )
                break
            else:
                break

        assert turn_res is not None and chosen_backend is not None and chosen_account is not None
        if failover_events:
            receipt["failover_events"] = failover_events

        receipt["startup_ms"] = turn_res.get("startup_ms", 0)
        receipt["executor_ms"] = turn_res.get("executor_ms", 0)
        receipt["model"] = turn_res.get("model", "unknown")
        receipt["reasoning_effort"] = turn_res.get("reasoning_effort", "unknown")
        receipt["sandbox"] = turn_res.get("sandbox", receipt["sandbox"])
        if chosen_backend == "codex":
            receipt["codex_ms"] = turn_res.get("executor_ms", 0)
            receipt["cli_service_tier"] = turn_res.get("cli_service_tier", "unknown")
        else:
            receipt["claude_ms"] = turn_res.get("executor_ms", 0)
            if turn_res.get("permission_denials"):
                receipt["permission_denials"] = turn_res["permission_denials"]

        out_sid = turn_res.get("thread_id") or turn_res.get("session_id")
        if out_sid:
            receipt["session_id"] = out_sid
            with STATE_LOCK:
                SESSION_OWNERS[out_sid] = (chosen_backend, chosen_account["id"])

        t_status = turn_res["status"]
        if t_status == "timeout":
            raise ValueError(f"{receipt['executor']} exceeded shared deadline and was interrupted")
        if t_status == "disconnected":
            diag_src = f"{turn_res.get('error') or ''}\n{turn_res.get('stderr_tail', '')}"
            receipt["diagnostic"] = diagnostic(diag_src)
            raise ValueError(str(turn_res.get("error") or "worker connection interrupted after dispatch"))
        if t_status != "completed":
            err_msg = turn_res.get("error_text") or str(turn_res.get("error") or t_status)
            receipt["diagnostic"] = diagnostic(f"{err_msg}\n{turn_res.get('stderr_tail', '')}")
            raise ValueError(f"{receipt['executor']} failed ({t_status}, diagnostic={receipt['diagnostic']}): {err_msg}")

        raw_reply = (turn_res.get("reply") or "").strip()
        if not raw_reply:
            raise ValueError(f"{receipt['executor']} returned an empty reply")

        receipt["full_summary"] = raw_reply
        receipt["status"] = "blocked" if raw_reply.startswith("[BLOCKED]") else "completed"

        if verify_cmd and receipt["status"] == "completed":
            rem_for_verify = eff_deadline - time.monotonic()
            verify_start = time.monotonic()
            v_status, v_code, v_out = run_verify_cmd(ws, verify_cmd, rem_for_verify)
            receipt["verify_ms"] = round((time.monotonic() - verify_start) * 1000)
            receipt["verification_status"] = v_status
            receipt["verify_exit_code"] = v_code
            if v_out:
                receipt["verify_output"] = v_out
            if v_status == "verify_failed":
                receipt["status"] = "failed"
                receipt["error"] = f"verify_cmd failed (exit code {v_code})"

        if include_git:
            receipt.update(observe_git(ws, eff_deadline))
    except Exception as exc:
        receipt["status"] = "failed"
        receipt["error"] = str(exc)
    finally:
        if locked_sid:
            with STATE_LOCK:
                ACTIVE_SESSIONS.discard(locked_sid)

    receipt["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return receipt


def compact_receipt(rec: dict) -> dict:
    fields = (
        "id",
        "backend",
        "account",
        "status",
        "session_id",
        "verification_status",
        "verify_exit_code",
        "failover_events",
        "startup_ms",
        "elapsed_ms",
    )
    compact = {k: rec[k] for k in fields if k in rec}
    compact["summary"] = make_one_line(rec.get("error") or rec.get("full_summary", ""))
    return compact


def run_batch(
    workspace: str,
    tasks: list[dict],
    max_concurrency: int | None = None,
    timeout_seconds: int = 480,
    verify_cmd: str | None = None,
    include_git: bool = False,
    on_item=None,
    settings_override: dict | None = None,
) -> tuple[dict, dict]:
    t0 = time.monotonic()
    ws = validate_workspace(workspace)

    if not isinstance(tasks, list) or not 1 <= len(tasks) <= MAX_BATCH_TASKS:
        raise ValueError(f"tasks must be a list of 1..{MAX_BATCH_TASKS} items")
    if type(timeout_seconds) is not int or not 30 <= timeout_seconds <= MAX_REQUEST_SECONDS:
        raise ValueError(f"timeout_seconds must be an integer between 30 and {MAX_REQUEST_SECONDS}")
    if max_concurrency is None:
        workers = len(tasks)
    elif type(max_concurrency) is int and 1 <= max_concurrency <= MAX_BATCH_TASKS:
        workers = min(max_concurrency, len(tasks))
    else:
        raise ValueError(f"max_concurrency must be an integer between 1 and {MAX_BATCH_TASKS}")

    if verify_cmd is not None and (not isinstance(verify_cmd, str) or not 0 < len(verify_cmd.strip()) <= 500):
        raise ValueError("batch verify_cmd must be 1..500 characters")
    verify_cmd = verify_cmd.strip() if verify_cmd else None
    batch_deadline = t0 + timeout_seconds
    prepared = []
    seen_ids = set()
    allowed_item_keys = set(TASK_COMMON_PROPS) | {"id"}

    for idx, item in enumerate(tasks):
        if not isinstance(item, dict) or set(item) - allowed_item_keys or "task" not in item:
            raise ValueError(f"subtask #{idx + 1} has invalid fields")
        item_budget = item.get("timeout_seconds", timeout_seconds)
        if type(item_budget) is not int or not 30 <= item_budget <= MAX_REQUEST_SECONDS:
            raise ValueError(f"subtask #{idx + 1} has invalid timeout_seconds")
        label = item.get("id") or f"task-{idx + 1}"
        if not isinstance(label, str) or label == "@batch":
            raise ValueError("invalid or reserved task id")
        if label in seen_ids:
            raise ValueError(f"duplicate subtask id: '{label}'")
        seen_ids.add(label)
        prepared.append((idx, label, item))

    results: list[dict | None] = [None] * len(prepared)
    details_map: dict[str, dict] = {}

    def _exec_one(entry):
        idx, label, item = entry
        item_budget = item.get("timeout_seconds", timeout_seconds)
        item_deadline = min(batch_deadline, time.monotonic() + item_budget)
        rec = run_task(
            workspace=str(ws),
            task=item["task"],
            backend=item.get("backend"),
            account=item.get("account"),
            allow_fallback=item.get("allow_fallback"),
            agent=item.get("agent", "worker"),
            sandbox=item.get("sandbox"),
            files_hint=item.get("files_hint"),
            verify_cmd=None if verify_cmd and str(item.get("verify_cmd", "")).strip() == verify_cmd else item.get("verify_cmd"),
            batch_verify=verify_cmd,
            session_id=item.get("session_id"),
            model=item.get("model"),
            reasoning_effort=item.get("reasoning_effort"),
            speed=item.get("speed"),
            timeout_seconds=min(item_budget, MAX_REQUEST_SECONDS),
            task_id=label,
            deadline=item_deadline,
            settings_override=settings_override,
        )
        return idx, label, compact_receipt(rec), rec

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_exec_one, entry) for entry in prepared]
        for fut in as_completed(futures):
            idx, label, compact, detail = fut.result()
            results[idx] = compact
            details_map[label] = detail
            if on_item:
                on_item(label, detail)

    failed = sum(1 for r in results if r and r["status"] == "failed")
    blocked = sum(1 for r in results if r and r["status"] == "blocked")
    overall = "failed" if failed == len(results) else ("partial" if (failed or blocked) else "completed")

    backends_used = sorted({r.get("backend", "unknown") for r in results if r})
    batch_receipt = {
        "executor": "AgyHands (batch)",
        "backends_used": backends_used,
        "status": overall,
        "workspace": str(ws),
        "total": len(results),
        "concurrency": workers,
        "failed": failed,
        "blocked": blocked,
        "results": results,
        "verification_status": "unverified",
    }
    if verify_cmd and overall == "completed":
        verify_start = time.monotonic()
        status, code, output = run_verify_cmd(ws, verify_cmd, batch_deadline - verify_start)
        batch_receipt["verify_ms"] = round((time.monotonic() - verify_start) * 1000)
        batch_receipt.update(verification_status=status, verify_exit_code=code)
        details_map["@batch"] = {
            "verification_status": status,
            "verify_exit_code": code,
            "verify_output": output,
        }
        if status == "verify_failed":
            batch_receipt.update(status="failed", error="batch verification failed")
    if include_git:
        batch_receipt.update(observe_git(ws, batch_deadline))
    batch_receipt["elapsed_seconds"] = round(time.monotonic() - t0, 2)
    return batch_receipt, details_map


def workspace_key(path: str | Path) -> str:
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def workspace_runs(workspace: str) -> dict:
    key = workspace_key(validate_workspace(workspace))
    with STATE_LOCK:
        active = [rid for rid in IN_FLIGHT.values() if JOBS[rid]["workspace"] == key]
        recent = [rid for rid in reversed(FINISHED) if JOBS[rid]["workspace"] == key][:3]
        return {
            "runs": [
                {"run_id": rid, "status": JOBS[rid]["receipt"]["status"], "task": JOBS[rid]["label"]}
                for rid in active + recent
            ]
        }


def submit(name: str, args: dict, background: bool) -> dict:
    signature = {"include_git": False, **args, "workspace": workspace_key(args["workspace"])}
    if name == TOOL_SINGLE:
        signature.setdefault("agent", "worker")
        signature.setdefault("backend", "auto")
    key = hashlib.sha256(json.dumps([name, signature], sort_keys=True, ensure_ascii=False).encode()).digest()
    with STATE_LOCK:
        run_id = IN_FLIGHT.get(key)
        if run_id:
            job = JOBS[run_id]
            owner = False
        else:
            run_id = uuid.uuid4().hex
            job = {
                "done": threading.Event(),
                "changed": threading.Condition(STATE_LOCK),
                "receipt": {"status": "running"},
                "details": {},
            }
            label = args.get("task", "")
            if name == TOOL_BATCH and isinstance(args.get("tasks"), list):
                label = ", ".join(
                    str(t.get("id") or t.get("task", ""))[:40]
                    for t in args["tasks"][:3]
                    if isinstance(t, dict)
                )
            job.update(workspace=workspace_key(args["workspace"]), label=make_one_line(str(label), 100))
            IN_FLIGHT[key] = run_id
            JOBS[run_id] = job
            owner = True

    def publish(label: str, detail: dict) -> None:
        with job["changed"]:
            job["details"][label] = detail
            job["changed"].notify_all()

    def execute() -> None:
        try:
            if name == TOOL_BATCH:
                receipt, details = run_batch(**args, on_item=publish)
            else:
                rec = run_task(**args)
                receipt = compact_receipt(rec)
                if args.get("include_git"):
                    receipt.update({k: v for k, v in rec.items() if k.startswith(("workspace_git_", "git_status_"))})
                details = {"task": rec}
        except Exception as exc:
            receipt, details = {"status": "failed", "error": str(exc)}, {}
        with STATE_LOCK:
            job["details"].update(details)
            job["receipt"] = receipt
            IN_FLIGHT.pop(key, None)
            FINISHED.append(run_id)
            if len(FINISHED) > MAX_STORED_RUNS:
                JOBS.pop(FINISHED.pop(0), None)
            job["done"].set()
            job["changed"].notify_all()

    if owner:
        if background:
            try:
                threading.Thread(target=execute, daemon=False).start()
            except RuntimeError:
                with STATE_LOCK:
                    JOBS.pop(run_id, None)
                    IN_FLIGHT.pop(key, None)
                    job["receipt"] = {"status": "failed", "error": "failed to start background worker thread"}
                    job["done"].set()
                    job["changed"].notify_all()
                raise
        else:
            execute()
    if not background:
        job["done"].wait()
    return {"run_id": run_id, **job["receipt"]}


def dispatch(method: str, params: dict) -> dict:
    if method == "initialize":
        versions = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
        requested = params.get("protocolVersion")
        return {
            "protocolVersion": requested if requested in versions else versions[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": VERSION},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL_SINGLE_DEF, TOOL_BATCH_DEF, TOOL_GET_RESULT_DEF, TOOL_POOL_STATUS_DEF]}
    if method != "tools/call":
        raise LookupError()

    name = params.get("name")
    args = params.get("arguments", {})
    if not isinstance(args, dict):
        raise ValueError("Invalid arguments")

    if name in (TOOL_SINGLE, TOOL_BATCH):
        schema = (TOOL_SINGLE_DEF if name == TOOL_SINGLE else TOOL_BATCH_DEF)["inputSchema"]
        if set(args) - schema["properties"].keys() or not set(schema["required"]).issubset(args):
            raise ValueError("Invalid dispatch arguments")
        args = dict(args)
        background = args.pop("background", True)
        if not isinstance(background, bool) or not isinstance(args.get("include_git", False), bool):
            raise ValueError("Invalid run options")
        payload = submit(name, args, background)
    elif name == TOOL_GET_RESULT and set(args) == {"workspace"}:
        payload = workspace_runs(args["workspace"])
    elif name == TOOL_GET_RESULT:
        if "run_id" not in args or set(args) - {"run_id", "task_id", "wait_seconds", "brief"}:
            raise ValueError("Invalid result arguments")
        wait = args.get("wait_seconds", 0)
        if type(wait) is not int or not 0 <= wait <= MAX_REQUEST_SECONDS:
            raise ValueError("Invalid wait_seconds")
        if "brief" in args and ("task_id" not in args or type(args["brief"]) is not bool):
            raise ValueError("brief requires task_id")
        with STATE_LOCK:
            job = JOBS.get(args["run_id"])
        if job is None:
            payload = {"status": "not_found", "error": "run_id not found, expired, or server restarted"}
        elif "task_id" in args:
            label = args["task_id"]
            with job["changed"]:
                job["changed"].wait_for(lambda: label in job["details"] or job["done"].is_set(), wait)
                detail = job["details"].get(label)
                if detail is None:
                    payload = {"status": "not_found"} if job["done"].is_set() else {"status": "running"}
                elif args.get("brief") and label != "@batch":
                    payload = compact_receipt(detail)
                else:
                    payload = detail
        elif not job["done"].wait(wait):
            payload = {"status": "running"}
        else:
            payload = job["receipt"]
        payload = {**args, **payload}
        payload.pop("wait_seconds", None)
    elif name == TOOL_POOL_STATUS:
        if set(args) - {"reset_cooldown", "backend", "account"}:
            raise ValueError("Invalid pool_status arguments")
        cleared = 0
        if args.get("reset_cooldown"):
            cleared = POOL.reset_cooldown(backend=args.get("backend"), account_id=args.get("account"))
        payload = POOL.status_report(load_settings())
        if args.get("reset_cooldown"):
            payload["cooldowns_cleared"] = cleared
    else:
        raise ValueError("Unknown tool")

    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "isError": payload.get("status") in ("failed", "not_found"),
    }


def _write_response(rid, response: dict) -> None:
    out = {"jsonrpc": "2.0", "id": rid, **response}
    payload = (json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8", "backslashreplace")
    with STDOUT_LOCK:
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()


def _handle_message(msg: dict) -> None:
    rid = msg.get("id")
    try:
        result = dispatch(msg["method"], msg.get("params", {}))
        response = {"result": result}
    except LookupError:
        response = {"error": {"code": -32601, "message": "Unknown method"}}
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        response = {"error": {"code": -32602, "message": str(exc)}}
    except Exception as exc:
        response = {"error": {"code": -32603, "message": f"Internal error: {exc}"}}
    _write_response(rid, response)


def main() -> None:
    active: list[threading.Thread] = []
    try:
        for line in sys.stdin.buffer:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except (ValueError, RecursionError) as exc:
                _write_response(None, {"error": {"code": -32700, "message": str(exc)}})
                continue
            if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
                _write_response(None, {"error": {"code": -32600, "message": "Invalid Request"}})
                continue
            if "id" not in msg:
                continue
            if msg.get("method") == "tools/call":
                t = threading.Thread(target=_handle_message, args=(msg,), daemon=False)
                t.start()
                active = [thread for thread in active if thread.is_alive()]
                active.append(t)
            else:
                _handle_message(msg)
        for thread in active:
            thread.join()
    finally:
        CODEX_POOL.close_all()


if __name__ == "__main__":
    main()

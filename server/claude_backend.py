"""Official headless Claude Code CLI runner (`claude -p --output-format json`)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from config import CLAUDE_EFFORTS, kill_process_tree
from pool import is_quota_error


def build_claude_command(
    *,
    cli: str,
    prompt: str,
    sandbox: str,
    model: str | None = None,
    effort: str | None = None,
    developer_instructions: str | None = None,
    session_id: str | None = None,
    strict_mcp_config: bool = True,
    no_chrome: bool = True,
) -> list[str]:
    cmd = [cli, "-p", prompt, "--output-format", "json"]

    if sandbox == "read-only":
        cmd.extend(
            [
                "--permission-mode",
                "plan",
                "--permission-prompts",
                "none",
                "--tools",
                "Read,Glob,Grep,WebSearch,WebFetch",
            ]
        )
    elif sandbox == "workspace-write":
        cmd.extend(
            [
                "--permission-mode",
                "acceptEdits",
                "--permission-prompts",
                "none",
                "--allowedTools",
                "Read,Edit,Write,MultiEdit,Glob,Grep,Bash",
            ]
        )
    elif sandbox == "danger-full-access":
        cmd.extend(["--permission-mode", "bypassPermissions", "--allow-dangerously-skip-permissions"])
    else:
        raise ValueError(f"unsupported sandbox mode: {sandbox}")

    if strict_mcp_config:
        cmd.append("--strict-mcp-config")
    if no_chrome:
        cmd.append("--no-chrome")

    if model:
        cmd.extend(["--model", model])
    if effort:
        mapped_effort = effort if effort in CLAUDE_EFFORTS else "max"
        cmd.extend(["--effort", mapped_effort])
    if developer_instructions:
        cmd.extend(["--append-system-prompt", developer_instructions])
    if session_id:
        cmd.extend(["--resume", session_id])

    return cmd


def _parse_claude_json(stdout_text: str) -> dict | None:
    text = (stdout_text or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    # Fallback: scan last JSON object line in case stray warnings preceded output
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                continue
    return None


def _extract_claude_usage(data: dict) -> dict:
    """Normalize token/cost metrics from Claude CLI JSON output (missing fields -> 0)."""
    raw = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    usage: dict = {}
    for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"):
        try:
            usage[key] = int(raw.get(key) or 0)
        except (TypeError, ValueError):
            usage[key] = 0
    try:
        usage["total_cost_usd"] = round(float(data.get("total_cost_usd") or 0.0), 6)
    except (TypeError, ValueError):
        usage["total_cost_usd"] = 0.0
    return usage


def run_claude_turn(
    *,
    cli: str,
    cwd: Path | str,
    prompt: str,
    sandbox: str = "workspace-write",
    model: str | None = None,
    effort: str | None = None,
    developer_instructions: str | None = None,
    session_id: str | None = None,
    config_dir: str | None = None,
    strict_mcp_config: bool = True,
    no_chrome: bool = True,
    deadline: float | None = None,
) -> dict:
    started = time.monotonic()
    eff_deadline = deadline if deadline is not None else (started + 300)
    rem = eff_deadline - time.monotonic()
    if rem <= 1:
        raise ValueError("shared deadline exhausted before starting Claude Code")

    cmd = build_claude_command(
        cli=cli,
        prompt=prompt,
        sandbox=sandbox,
        model=model,
        effort=effort,
        developer_instructions=developer_instructions,
        session_id=session_id,
        strict_mcp_config=strict_mcp_config,
        no_chrome=no_chrome,
    )

    env = os.environ.copy()
    default_claude_dir = str((Path.home() / ".claude").resolve())
    if config_dir and str(Path(config_dir).expanduser().resolve()) != default_claude_dir:
        env["CLAUDE_CONFIG_DIR"] = str(Path(config_dir).expanduser().resolve())
    else:
        env.pop("CLAUDE_CONFIG_DIR", None)

    launch_at = time.monotonic()
    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=out_f,
            stderr=err_f,
            env=env,
            start_new_session=os.name == "posix",
        )
        timed_out = False
        try:
            proc.wait(timeout=max(1.0, eff_deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_process_tree(proc)

        out_f.seek(0)
        err_f.seek(0)
        stdout_text = out_f.read(2 * 1024 * 1024).decode("utf-8", "replace")
        stderr_text = err_f.read(65536).decode("utf-8", "replace")
        rc = proc.returncode

    executor_ms = round((time.monotonic() - launch_at) * 1000)
    startup_ms = round((launch_at - started) * 1000)

    if timed_out:
        return {
            "session_id": session_id,
            "model": model or "unknown",
            "reasoning_effort": effort or "unknown",
            "sandbox": sandbox,
            "status": "timeout",
            "error_text": "Claude Code exceeded shared deadline and was terminated",
            "quota_exceeded": False,
            "mutated": True,
            "reply": "",
            "startup_ms": startup_ms,
            "executor_ms": executor_ms,
            "stderr_tail": stderr_text[-4000:],
        }

    data = _parse_claude_json(stdout_text)
    if data is None:
        combined = f"{stderr_text}\n{stdout_text}".strip()
        quota_hit = is_quota_error(combined)
        return {
            "session_id": session_id,
            "model": model or "unknown",
            "reasoning_effort": effort or "unknown",
            "sandbox": sandbox,
            "status": "failed",
            "error_text": combined[-1000:] or f"Claude Code exited with code {rc} without JSON output",
            "quota_exceeded": quota_hit,
            "mutated": False,
            "reply": "",
            "startup_ms": startup_ms,
            "executor_ms": executor_ms,
            "stderr_tail": stderr_text[-4000:],
        }

    is_err = bool(data.get("is_error")) or rc != 0
    result_text = str(data.get("result") or "").strip()
    api_status = data.get("api_error_status")
    num_turns = int(data.get("num_turns") or 0)
    model_usage = data.get("modelUsage")
    resolved_model = model or "unknown"
    if isinstance(model_usage, dict) and model_usage:
        first_key = next(iter(model_usage.keys()))
        first_val = model_usage.get(first_key)
        if isinstance(first_val, dict) and first_val.get("canonicalModel"):
            resolved_model = str(first_val["canonicalModel"])
        else:
            resolved_model = str(first_key)

    err_source = f"{result_text}\n{stderr_text}"
    quota_hit = is_quota_error(err_source, api_status=api_status) if is_err else False
    # If sandbox is read-only or failed on turn <= 1 before tool loops, no workspace mutation occurred
    mutated = (sandbox != "read-only") and (num_turns > 1)

    return {
        "session_id": data.get("session_id") or session_id,
        "model": resolved_model,
        "reasoning_effort": (effort if effort in CLAUDE_EFFORTS else "max") if effort else "unknown",
        "sandbox": sandbox,
        "status": "failed" if is_err else "completed",
        "error_text": result_text or stderr_text.strip() or f"Claude Code exited with code {rc}",
        "quota_exceeded": quota_hit,
        "mutated": mutated,
        "reply": "" if is_err else result_text,
        "num_turns": num_turns,
        "usage": _extract_claude_usage(data),
        "permission_denials": data.get("permission_denials") or [],
        "startup_ms": startup_ms,
        "executor_ms": executor_ms,
        "stderr_tail": stderr_text[-4000:],
    }

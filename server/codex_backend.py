"""Multi-account resident codex app-server client pool with mutation tracking."""
from __future__ import annotations

import atexit
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time

from __init__ import VERSION
from config import PLUGIN_ROOT, kill_process_tree, normalize_sandbox
from pool import is_quota_error

NON_MUTATING_ITEMS = frozenset({"agentMessage", "reasoning", "userMessage", "plan", "systemMessage"})

_CODEX_USAGE_FIELDS = (
    ("input_tokens", ("inputTokens", "input_tokens")),
    ("cached_input_tokens", ("cachedInputTokens", "cached_input_tokens")),
    ("output_tokens", ("outputTokens", "output_tokens")),
    ("reasoning_output_tokens", ("reasoningOutputTokens", "reasoning_output_tokens")),
    ("total_tokens", ("totalTokens", "total_tokens")),
)


def _usage_breakdown(raw) -> dict | None:
    """Normalize one camelCase/snake_case Codex token breakdown into snake_case ints."""
    if not isinstance(raw, dict):
        return None
    out: dict = {}
    for key, aliases in _CODEX_USAGE_FIELDS:
        for alias in aliases:
            if raw.get(alias) is not None:
                try:
                    out[key] = int(raw[alias])
                except (TypeError, ValueError):
                    pass
                break
    if not out:
        return None
    if "total_tokens" not in out:
        out["total_tokens"] = out.get("input_tokens", 0) + out.get("output_tokens", 0)
    return out


def _turn_usage(raw, baseline: dict | None) -> tuple[dict | None, dict | None]:
    """Return (turn_usage, baseline) from a tokenUsage payload.

    Codex reports thread-cumulative ``total`` plus the latest request's ``last``.
    The first notification of a turn fixes ``baseline = total - last`` (usage before
    this turn), so resumed threads only count this turn's tokens.
    """
    if not isinstance(raw, dict):
        return None, baseline
    total = _usage_breakdown(raw.get("total") or raw.get("total_token_usage"))
    last = _usage_breakdown(raw.get("last") or raw.get("last_token_usage"))
    if total is None:
        flat = _usage_breakdown(raw)
        return flat, baseline
    if baseline is None:
        baseline = {k: v - (last or {}).get(k, 0) for k, v in total.items()} if last else {k: 0 for k in total}
    turn = {k: max(0, v - baseline.get(k, 0)) for k, v in total.items()}
    return turn, baseline


class AppServerClient:
    """Thread-safe resident codex app-server client bound to one CODEX_HOME."""

    def __init__(self, cli_path: str, cwd=None, codex_home: str | None = None, account_id: str = "default"):
        self.cli = cli_path
        self.cwd = str(cwd or PLUGIN_ROOT)
        self.codex_home = codex_home
        self.account_id = account_id
        self.proc = None
        self._next_id = 1
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending: dict[int, queue.Queue] = {}
        self._thread_queues: dict[str, queue.Queue] = {}
        self._early_events: dict[str, list[dict]] = {}
        self._stderr_chunks: list[str] = []
        self._stderr_len = 0
        self._closed = False

    def is_alive(self) -> bool:
        return not self._closed and self.proc is not None and self.proc.poll() is None

    def stderr_tail(self) -> str:
        with self._lock:
            return "".join(self._stderr_chunks)[-8000:]

    def start(self, timeout: float = 30) -> dict:
        env = os.environ.copy()
        default_codex_dir = str((Path.home() / ".codex").resolve())
        if self.codex_home and str(Path(self.codex_home).expanduser().resolve()) != default_codex_dir:
            env["CODEX_HOME"] = str(Path(self.codex_home).expanduser().resolve())
        else:
            env.pop("CODEX_HOME", None)
        self.proc = subprocess.Popen(
            [self.cli, "app-server"],
            cwd=self.cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            start_new_session=os.name == "posix",
        )
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        try:
            res = self.request(
                "initialize",
                {
                    "clientInfo": {"title": "AgyHands", "name": "agy-hands", "version": VERSION},
                    "capabilities": {
                        "experimentalApi": False,
                        "optOutNotificationMethods": [
                            "item/agentMessage/delta",
                            "item/reasoning/summaryTextDelta",
                            "item/reasoning/summaryPartAdded",
                            "item/reasoning/textDelta",
                        ],
                    },
                },
                timeout=timeout,
            )
            self.notify("initialized", {})
            return res
        except Exception:
            self.close()
            raise

    def _read_stderr(self) -> None:
        if not self.proc or not self.proc.stderr:
            return
        for raw in self.proc.stderr:
            text = raw.decode("utf-8", "replace")
            with self._lock:
                self._stderr_chunks.append(text)
                self._stderr_len += len(text)
                while self._stderr_len > 16000 and len(self._stderr_chunks) > 1:
                    self._stderr_len -= len(self._stderr_chunks.pop(0))

    def _read_stdout(self) -> None:
        if not self.proc or not self.proc.stdout:
            return
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if isinstance(msg, dict):
                self._dispatch_incoming(msg)
        with self._lock:
            self._closed = True
            for q in self._pending.values():
                q.put({"error": {"code": -32000, "message": "codex app-server disconnected"}})
            self._pending.clear()
            for q in self._thread_queues.values():
                q.put({"method": "__eof__", "params": {}})

    def _dispatch_incoming(self, msg: dict) -> None:
        if "id" in msg and "method" in msg:
            try:
                self._send(
                    {
                        "id": msg["id"],
                        "error": {"code": -32601, "message": f"Unsupported: {msg['method']}"},
                    }
                )
            except Exception:
                pass
            return
        if "id" in msg:
            with self._lock:
                q = self._pending.pop(msg["id"], None)
            if q is not None:
                q.put(msg)
            return
        params = msg.get("params")
        if not isinstance(params, dict):
            return
        tid = params.get("threadId") or (params.get("thread") or {}).get("id")
        if not tid:
            return
        with self._lock:
            q = self._thread_queues.get(tid)
            if q is not None:
                q.put(msg)
            else:
                buf = self._early_events.setdefault(tid, [])
                if len(buf) < 256:
                    buf.append(msg)

    def _register_thread(self, tid: str) -> queue.Queue:
        with self._lock:
            q = self._thread_queues.get(tid)
            if q is None:
                q = queue.Queue()
                self._thread_queues[tid] = q
            for ev in self._early_events.pop(tid, []):
                q.put(ev)
            return q

    def _unregister_thread(self, tid: str | None) -> None:
        if not tid:
            return
        with self._lock:
            self._thread_queues.pop(tid, None)
            self._early_events.pop(tid, None)

    def _send(self, obj: dict) -> None:
        payload = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8", "backslashreplace")
        with self._write_lock:
            if not self.proc or not self.proc.stdin or self._closed:
                raise RuntimeError("codex app-server disconnected")
            try:
                self.proc.stdin.write(payload)
                self.proc.stdin.flush()
            except OSError as exc:
                raise RuntimeError(f"codex app-server write failed: {exc}") from exc

    def request(self, method: str, params: dict, timeout: float = 60) -> dict:
        q: queue.Queue = queue.Queue()
        with self._lock:
            if self._closed:
                raise RuntimeError("codex app-server disconnected")
            rid = self._next_id
            self._next_id += 1
            self._pending[rid] = q
        try:
            self._send({"id": rid, "method": method, "params": params})
        except Exception:
            with self._lock:
                self._pending.pop(rid, None)
            raise
        try:
            msg = q.get(timeout=timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(rid, None)
            raise TimeoutError(f"codex app-server {method} timed out")
        if "error" in msg:
            err = msg["error"]
            detail = err.get("message") if isinstance(err, dict) else str(err)
            raise RuntimeError(f"codex app-server {method} failed: {detail}")
        return msg.get("result", {})

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send({"method": method, "params": params or {}})

    def interrupt(self, thread_id: str, turn_id: str | None, timeout: float = 10) -> dict:
        return self.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=timeout)

    def run_turn(
        self,
        *,
        cwd: Path | str,
        prompt: str,
        model: str | None = None,
        effort: str | None = None,
        service_tier: str | None = None,
        sandbox: str = "workspace-write",
        developer_instructions: str | None = None,
        thread_id: str | None = None,
        deadline: float | None = None,
        on_turn_started=None,
    ) -> dict:
        started = time.monotonic()
        eff_deadline = deadline if deadline is not None else (started + 300)
        rem = eff_deadline - time.monotonic()
        if rem <= 1:
            raise ValueError("shared deadline exhausted before starting Codex")

        config_override = {}
        if effort:
            config_override["model_reasoning_effort"] = effort
        if service_tier:
            config_override["service_tier"] = service_tier

        tid = thread_id
        q = None
        dispatched = False
        mutated = False
        tool_calls = 0
        token_usage: dict | None = None
        usage_baseline: dict | None = None
        try:
            if thread_id:
                q = self._register_thread(thread_id)
                th = self.request(
                    "thread/resume",
                    {
                        "threadId": thread_id,
                        "cwd": str(cwd),
                        "model": model,
                        "approvalPolicy": "never",
                        "sandbox": sandbox,
                        "serviceTier": service_tier,
                        "developerInstructions": developer_instructions or None,
                        "config": config_override or None,
                    },
                    timeout=min(60, max(1, eff_deadline - time.monotonic())),
                )
            else:
                th = self.request(
                    "thread/start",
                    {
                        "cwd": str(cwd),
                        "model": model,
                        "approvalPolicy": "never",
                        "sandbox": sandbox,
                        "serviceTier": service_tier,
                        "developerInstructions": developer_instructions or None,
                        "ephemeral": False,
                        "config": config_override or None,
                    },
                    timeout=min(60, max(1, eff_deadline - time.monotonic())),
                )
                tid = (th.get("thread") or {}).get("id") or th.get("threadId")
                q = self._register_thread(tid)

            tid = (th.get("thread") or {}).get("id") or th.get("threadId") or tid
            rem = eff_deadline - time.monotonic()
            if rem <= 1:
                raise ValueError("shared deadline exhausted before starting Codex turn")

            turn_params: dict = {
                "threadId": tid,
                "input": [{"type": "text", "text": prompt, "text_elements": []}],
            }
            if model:
                turn_params["model"] = model
            if effort:
                turn_params["effort"] = effort
            if service_tier:
                turn_params["serviceTier"] = service_tier

            turn_started_at = time.monotonic()
            dispatched = True
            turn_res = self.request("turn/start", turn_params, timeout=min(60, max(1, rem)))
            turn_id = (turn_res.get("turn") or {}).get("id") or turn_res.get("turnId")
            if on_turn_started:
                on_turn_started(tid, turn_id)

            last_msg = ""
            turn_status = None
            turn_error = None
            timed_out = False
            foreign_events = 0

            while True:
                rem = eff_deadline - time.monotonic()
                if rem <= 0:
                    timed_out = True
                    try:
                        self.interrupt(tid, turn_id, timeout=5)
                    except Exception:
                        pass
                    grace = time.monotonic() + 5
                    while time.monotonic() < grace:
                        try:
                            ev = q.get(timeout=max(0.05, grace - time.monotonic()))
                        except queue.Empty:
                            break
                        if ev.get("method") == "turn/completed":
                            ev_turn = (ev.get("params") or {}).get("turn") or {}
                            if not turn_id or ev_turn.get("id") == turn_id:
                                turn_status = ev_turn.get("status")
                                break
                    break
                try:
                    ev = q.get(timeout=min(0.5, rem))
                except queue.Empty:
                    continue
                method = ev.get("method", "")
                if method == "__eof__":
                    turn_status = "disconnected"
                    turn_error = "codex app-server disconnected after dispatch (not auto-replayed)"
                    break
                ev_params = ev.get("params") or {}
                ev_tid = ev_params.get("threadId")
                if ev_tid and ev_tid != tid:
                    foreign_events += 1
                    continue
                if method == "item/completed":
                    ev_turn_id = ev_params.get("turnId")
                    if ev_turn_id and turn_id and ev_turn_id != turn_id:
                        foreign_events += 1
                        continue
                    item = ev_params.get("item") or {}
                    item_type = item.get("type")
                    if item_type and item_type not in NON_MUTATING_ITEMS:
                        mutated = True
                        tool_calls += 1
                    if item_type == "agentMessage":
                        text = item.get("text")
                        if not text and isinstance(item.get("content"), list):
                            text = "".join(c.get("text", "") for c in item["content"] if isinstance(c, dict))
                        if text:
                            last_msg = text
                elif method == "thread/tokenUsage/updated":
                    ev_turn_id = ev_params.get("turnId")
                    if ev_turn_id and turn_id and ev_turn_id != turn_id:
                        continue
                    parsed, usage_baseline = _turn_usage(
                        ev_params.get("tokenUsage") or ev_params.get("token_usage"), usage_baseline
                    )
                    if parsed:
                        token_usage = parsed
                elif method == "turn/completed":
                    ev_turn = ev_params.get("turn") or {}
                    if not turn_id or ev_turn.get("id") == turn_id:
                        turn_status = ev_turn.get("status")
                        turn_error = ev_turn.get("error")
                        for raw_usage in (
                            ev_turn.get("tokenUsage"),
                            ev_turn.get("usage"),
                            ev_params.get("tokenUsage"),
                            ev_params.get("usage"),
                        ):
                            parsed, usage_baseline = _turn_usage(raw_usage, usage_baseline)
                            if parsed:
                                token_usage = parsed
                                break
                        break

            err_msg = (
                turn_error.get("message")
                if isinstance(turn_error, dict)
                else (str(turn_error) if turn_error else "")
            )
            quota_hit = is_quota_error(f"{err_msg}\n{self.stderr_tail()}") if turn_status != "completed" else False

            return {
                "thread_id": tid,
                "turn_id": turn_id,
                "model": th.get("model") or model or "unknown",
                "reasoning_effort": th.get("reasoningEffort") or effort or "unknown",
                "sandbox": normalize_sandbox(th.get("sandbox"), sandbox),
                "cli_service_tier": th.get("serviceTier") or service_tier or "unknown",
                "status": "timeout" if timed_out else (turn_status or "unknown"),
                "error": turn_error,
                "error_text": err_msg,
                "quota_exceeded": quota_hit,
                "mutated": mutated,
                "tool_calls": tool_calls,
                "num_turns": max(1, tool_calls + 1),
                "usage": token_usage or {},
                "reply": last_msg.strip(),
                "dispatched": dispatched,
                "foreign_events": foreign_events,
                "startup_ms": round((turn_started_at - started) * 1000),
                "executor_ms": round((time.monotonic() - turn_started_at) * 1000),
            }
        finally:
            self._unregister_thread(tid)

    def close(self) -> None:
        with self._lock:
            self._closed = True
        if self.proc:
            try:
                if self.proc.stdin and not self.proc.stdin.closed:
                    self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=3)
            except Exception:
                kill_process_tree(self.proc)
            for stream in (self.proc.stdout, self.proc.stderr):
                try:
                    if stream and not stream.closed:
                        stream.close()
                except Exception:
                    pass


class CodexServerPool:
    """Manages one resident AppServerClient per (cli, codex_home) profile."""

    def __init__(self):
        self._lock = threading.Lock()
        self._clients: dict[tuple[str, str], AppServerClient] = {}

    def get(
        self,
        cli: str,
        cwd: Path | str,
        *,
        codex_home: str | None = None,
        account_id: str = "default",
        timeout: float = 30,
    ) -> AppServerClient:
        key = (cli, str(codex_home or ""))
        with self._lock:
            existing = self._clients.get(key)
            if existing is not None and existing.is_alive():
                return existing
            if existing is not None:
                existing.close()
                self._clients.pop(key, None)
            client = AppServerClient(cli, cwd=cwd, codex_home=codex_home, account_id=account_id)
            client.start(timeout=timeout)
            self._clients[key] = client
            return client

    def close_all(self) -> None:
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for c in clients:
            c.close()


CODEX_POOL = CodexServerPool()
atexit.register(CODEX_POOL.close_all)

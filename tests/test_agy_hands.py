"""Comprehensive stdlib unittest suite for AgyHands."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

# Isolate every on-disk side effect (settings, pool state, usage ledger) BEFORE importing the
# server modules: config resolves AGY_HANDS_HOME at import time, and run_task appends to the
# ledger, so running the suite must never touch the user's real ~/.agy-hands directory.
_ISOLATED_ENV_KEYS = ("AGY_HANDS_HOME", "AGY_HANDS_LEDGER_FILE", "AGY_HANDS_STATE_FILE", "AGY_HANDS_SETTINGS")
_ORIG_ENV = {k: os.environ.get(k) for k in _ISOLATED_ENV_KEYS}
TEST_HOME = Path(tempfile.mkdtemp(prefix="agy-hands-test-"))
os.environ["AGY_HANDS_HOME"] = str(TEST_HOME)
os.environ["AGY_HANDS_LEDGER_FILE"] = str(TEST_HOME / "usage_ledger.jsonl")
os.environ["AGY_HANDS_STATE_FILE"] = str(TEST_HOME / "pool_state.json")
os.environ.pop("AGY_HANDS_SETTINGS", None)

import agy_hands_mcp as srv  # noqa: E402
from claude_backend import build_claude_command  # noqa: E402
import config  # noqa: E402
import ledger  # noqa: E402
from pool import AccountPool, is_quota_error, parse_retry_after_seconds  # noqa: E402


def tearDownModule():
    srv.CODEX_POOL.close_all()
    for key, value in _ORIG_ENV.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    shutil.rmtree(TEST_HOME, ignore_errors=True)


class IsolationGuardTests(unittest.TestCase):
    def test_side_effect_paths_are_isolated(self):
        real_home = Path.home() / ".agy-hands"
        for p in (config.USER_HOME_DIR, config.USER_SETTINGS_FILE, ledger.default_ledger_file(), srv.POOL.state_file):
            self.assertTrue(Path(p).resolve().is_relative_to(TEST_HOME.resolve()), p)
            self.assertFalse(Path(p).resolve().is_relative_to(real_home.resolve()), p)


FAKE_CODEX_SCRIPT = textwrap.dedent(
    """\
    import json, os, sys, time

    if len(sys.argv) >= 2 and sys.argv[1] == "--version":
        print("codex-cli 0.999.0-fake")
        sys.exit(0)

    home = os.environ.get("CODEX_HOME", "default")
    mode = os.environ.get("FAKE_CODEX_MODE", "ok")
    if os.path.basename(home) == "quota_acc":
        mode = "quota"
    elif os.path.basename(home) == "mutated_quota_acc":
        mode = "mutated_quota"

    thread_seq = 0
    turn_seq = 0

    def send(obj):
        sys.stdout.write(json.dumps(obj) + "\\n")
        sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}

        if method == "initialize":
            send({"id": rid, "result": {"serverInfo": {"name": "fake-codex"}}})
        elif method == "initialized":
            continue
        elif method == "thread/start":
            thread_seq += 1
            tid = f"th-{os.path.basename(home)}-{thread_seq}"
            send({"id": rid, "result": {"thread": {"id": tid}, "model": params.get("model") or "gpt-5-codex", "reasoningEffort": "medium", "sandbox": params.get("sandbox") or "workspace-write"}})
        elif method == "thread/resume":
            tid = params["threadId"]
            send({"id": rid, "result": {"thread": {"id": tid}, "model": params.get("model") or "gpt-5-codex", "reasoningEffort": "medium", "sandbox": params.get("sandbox") or "workspace-write"}})
        elif method == "turn/start":
            turn_seq += 1
            tid = params["threadId"]
            turn_id = f"turn-{turn_seq}"
            send({"id": rid, "result": {"turn": {"id": turn_id}}})
            if mode == "quota":
                send({"method": "turn/completed", "params": {"threadId": tid, "turn": {"id": turn_id, "status": "failed", "error": {"message": "429 usage limit reached, try again in 15 minutes"}}}})
            elif mode == "mutated_quota":
                send({"method": "item/completed", "params": {"threadId": tid, "turnId": turn_id, "item": {"type": "fileChange", "path": "a.py"}}})
                send({"method": "turn/completed", "params": {"threadId": tid, "turn": {"id": turn_id, "status": "failed", "error": {"message": "usage limit reached mid-turn, try again in 20 minutes"}}}})
            else:
                text = f"codex-ok from {os.path.basename(home)}"
                send({"method": "item/completed", "params": {"threadId": tid, "turnId": turn_id, "item": {"type": "agentMessage", "text": text}}})
                send({"method": "turn/completed", "params": {"threadId": tid, "turn": {"id": turn_id, "status": "completed"}}})
        elif method == "turn/interrupt":
            send({"id": rid, "result": {}})
        else:
            if rid is not None:
                send({"id": rid, "error": {"code": -32601, "message": f"unknown {method}"}})
    """
)


FAKE_CLAUDE_SCRIPT = textwrap.dedent(
    """\
    import json, os, sys

    if "--version" in sys.argv:
        print("2.1.337 (Claude Code fake)")
        sys.exit(0)

    cfg = os.environ.get("CLAUDE_CONFIG_DIR", "default")
    base = os.path.basename(cfg)
    resume = None
    if "--resume" in sys.argv:
        resume = sys.argv[sys.argv.index("--resume") + 1]

    if base == "claude_quota":
        print(json.dumps({
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "api_error_status": 429,
            "num_turns": 1,
            "result": "You have hit your 5-hour limit; resets in 2 hours.",
            "session_id": resume or "cl-err-1",
            "modelUsage": {"claude-sonnet-4-6": {"canonicalModel": "claude-sonnet-4-6"}},
        }))
        sys.exit(1)

    sid = resume or f"cl-{base}-001"
    print(json.dumps({
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "api_error_status": None,
        "num_turns": 1,
        "result": f"claude-ok from {base} (resumed={bool(resume)})",
        "session_id": sid,
        "permission_denials": [],
        "modelUsage": {"claude-opus-5-5": {"canonicalModel": "claude-opus-5-5"}},
    }))
    """
)


def _write_executable_wrapper(directory: Path, name: str, script_body: str) -> Path:
    py_file = directory / f"_{name}.py"
    py_file.write_text(script_body, encoding="utf-8")
    if os.name == "nt":
        wrapper = directory / f"{name}.cmd"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{py_file}" %*\r\n', encoding="utf-8")
    else:
        wrapper = directory / name
        wrapper.write_text(f'#!/usr/bin/env sh\nexec "{sys.executable}" "{py_file}" "$@"\n', encoding="utf-8")
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return wrapper


class QuotaHelperTests(unittest.TestCase):
    def test_quota_detection(self):
        self.assertTrue(is_quota_error("You hit your 5-hour usage limit"))
        self.assertTrue(is_quota_error("HTTP 429 Too Many Requests"))
        self.assertTrue(is_quota_error("insufficient_quota"))
        self.assertTrue(is_quota_error("anything", api_status=429))
        self.assertFalse(is_quota_error("SyntaxError: unexpected EOF"))

    def test_retry_after_parsing(self):
        self.assertEqual(parse_retry_after_seconds("try again in 15 minutes", 1800), 900)
        self.assertEqual(parse_retry_after_seconds("resets in 1h 30m", 1800), 5400)
        self.assertEqual(parse_retry_after_seconds("retry after 45s", 1800), 45)
        self.assertEqual(parse_retry_after_seconds("no time mentioned", 1200), 1200)

    def test_claude_command_builder_sandboxes(self):
        ro = build_claude_command(cli="claude", prompt="hi", sandbox="read-only", effort="ultra")
        self.assertIn("--permission-mode", ro)
        self.assertIn("plan", ro)
        self.assertIn("--strict-mcp-config", ro)
        self.assertIn("--no-chrome", ro)
        self.assertIn("max", ro)  # ultra clamped to max

        rw = build_claude_command(cli="claude", prompt="hi", sandbox="workspace-write", session_id="sid-1")
        self.assertIn("acceptEdits", rw)
        self.assertIn("--resume", rw)
        self.assertIn("sid-1", rw)


class DualEngineFailoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.ws = self.base / "ws"
        self.ws.mkdir()
        self.fake_codex = _write_executable_wrapper(self.base, "codex", FAKE_CODEX_SCRIPT)
        self.fake_claude = _write_executable_wrapper(self.base, "claude", FAKE_CLAUDE_SCRIPT)
        self.state_file = self.base / "pool_state.json"
        self.orig_pool = srv.POOL
        srv.POOL = AccountPool(state_file=self.state_file)
        srv.SESSION_OWNERS.clear()
        srv.CODEX_POOL.close_all()

    def tearDown(self):
        srv.CODEX_POOL.close_all()
        srv.POOL = self.orig_pool
        self.tmp.cleanup()

    def _make_settings(self, *, codex_accounts=None, claude_accounts=None, cross_fallback=False):
        return {
            "default_backend": "auto",
            "auto_order": ["codex", "claude"],
            "cross_backend_fallback": cross_fallback,
            "defaults_from": "worker",
            "codex": {
                "cli_path": str(self.fake_codex),
                "model": None,
                "reasoning_effort": None,
                "speed": None,
                "cooldown_seconds": 600,
                "failover_on_quota": True,
                "accounts": codex_accounts
                or [
                    {"id": "team-a", "label": "Team A", "codex_home": str(self.base / "quota_acc"), "enabled": True},
                    {"id": "team-b", "label": "Team B", "codex_home": str(self.base / "healthy_b"), "enabled": True},
                ],
            },
            "claude": {
                "cli_path": str(self.fake_claude),
                "model": None,
                "reasoning_effort": None,
                "strict_mcp_config": True,
                "no_chrome": True,
                "cooldown_seconds": 600,
                "failover_on_quota": True,
                "accounts": claude_accounts
                or [
                    {"id": "pro-1", "label": "Claude Pro", "config_dir": str(self.base / "claude_ok"), "enabled": True},
                ],
            },
        }

    def test_codex_seamless_failover_on_quota(self):
        settings = self._make_settings()
        rec = srv.run_task(
            workspace=str(self.ws),
            task="Inspect repo",
            backend="codex",
            sandbox="read-only",
            settings_override=settings,
        )
        self.assertEqual(rec["status"], "completed")
        self.assertEqual(rec["backend"], "codex")
        self.assertEqual(rec["account"], "team-b")
        self.assertIn("healthy_b", rec["full_summary"])
        self.assertEqual(len(rec["failover_events"]), 1)
        self.assertEqual(rec["failover_events"][0]["from"], "codex:team-a")
        self.assertEqual(rec["failover_events"][0]["to"], "codex:team-b")
        self.assertEqual(rec["failover_events"][0]["cooldown_seconds"], 900)  # parsed "15 minutes"

        # team-a must now be in cooldown so the next call goes straight to team-b without failover
        cd = srv.POOL.get_cooldown("codex", "team-a")
        self.assertIsNotNone(cd)
        rec2 = srv.run_task(
            workspace=str(self.ws),
            task="Second check",
            backend="codex",
            sandbox="read-only",
            settings_override=settings,
        )
        self.assertEqual(rec2["status"], "completed")
        self.assertEqual(rec2["account"], "team-b")
        self.assertNotIn("failover_events", rec2)

    def test_codex_post_mutation_quota_does_not_replay_writes(self):
        settings = self._make_settings(
            codex_accounts=[
                {"id": "mut-a", "label": "Mut A", "codex_home": str(self.base / "mutated_quota_acc"), "enabled": True},
                {"id": "healthy-b", "label": "Healthy B", "codex_home": str(self.base / "healthy_b"), "enabled": True},
            ]
        )
        rec = srv.run_task(
            workspace=str(self.ws),
            task="Edit files",
            backend="codex",
            sandbox="workspace-write",
            settings_override=settings,
        )
        self.assertEqual(rec["status"], "failed")
        self.assertIn("auto-replay was skipped", rec["error"])
        # Exhausted account is still cooled down so the next call goes straight to healthy-b
        self.assertIsNotNone(srv.POOL.get_cooldown("codex", "mut-a"))
        rec2 = srv.run_task(
            workspace=str(self.ws),
            task="Continue work",
            backend="codex",
            sandbox="workspace-write",
            settings_override=settings,
        )
        self.assertEqual(rec2["status"], "completed")
        self.assertEqual(rec2["account"], "healthy-b")

    def test_cross_backend_failover_codex_to_claude(self):
        settings = self._make_settings(
            codex_accounts=[
                {"id": "only-codex", "label": "Codex", "codex_home": str(self.base / "quota_acc"), "enabled": True},
            ],
            cross_fallback=True,
        )
        rec = srv.run_task(
            workspace=str(self.ws),
            task="Fallback to Claude",
            backend="auto",
            sandbox="read-only",
            settings_override=settings,
        )
        self.assertEqual(rec["status"], "completed")
        self.assertEqual(rec["backend"], "claude")
        self.assertEqual(rec["account"], "pro-1")
        self.assertEqual(rec["model"], "claude-opus-5-5")
        self.assertEqual(rec["failover_events"][0]["to"], "claude:pro-1")

    def test_claude_multi_account_failover_and_session_resume(self):
        settings = self._make_settings(
            claude_accounts=[
                {"id": "cl-1", "label": "Claude 1", "config_dir": str(self.base / "claude_quota"), "enabled": True},
                {"id": "cl-2", "label": "Claude 2", "config_dir": str(self.base / "claude_ok"), "enabled": True},
            ]
        )
        rec = srv.run_task(
            workspace=str(self.ws),
            task="Audit architecture",
            backend="claude",
            sandbox="read-only",
            settings_override=settings,
        )
        self.assertEqual(rec["status"], "completed")
        self.assertEqual(rec["account"], "cl-2")
        self.assertIn("resumed=False", rec["full_summary"])
        sid = rec["session_id"]

        rec2 = srv.run_task(
            workspace=str(self.ws),
            task="Follow-up audit",
            session_id=sid,
            sandbox="read-only",
            settings_override=settings,
        )
        self.assertEqual(rec2["status"], "completed")
        self.assertEqual(rec2["backend"], "claude")
        self.assertEqual(rec2["account"], "cl-2")
        self.assertTrue(rec2.get("resumed"))
        self.assertIn("resumed=True", rec2["full_summary"])

    def test_mixed_codex_and_claude_parallel_batch_with_shared_verify(self):
        settings = self._make_settings(
            codex_accounts=[
                {"id": "team-b", "label": "Team B", "codex_home": str(self.base / "healthy_b"), "enabled": True},
            ]
        )
        batch, details = srv.run_batch(
            workspace=str(self.ws),
            tasks=[
                {"id": "impl", "backend": "codex", "task": "Implement core"},
                {"id": "review", "backend": "claude", "agent": "reviewer", "task": "Review architecture"},
            ],
            verify_cmd=f'"{sys.executable}" -c "print(\'SHARED_OK\')"',
            settings_override=settings,
        )
        self.assertEqual(batch["status"], "completed")
        self.assertEqual(batch["backends_used"], ["claude", "codex"])
        self.assertEqual(batch["verification_status"], "verified")
        self.assertIn("SHARED_OK", details["@batch"]["verify_output"])
        self.assertEqual(details["impl"]["backend"], "codex")
        self.assertEqual(details["review"]["backend"], "claude")

    def test_mcp_dispatch_pool_status_and_reset(self):
        srv.POOL.mark_cooldown("codex", "team-a", "429 test", 300)
        res = srv.dispatch("tools/call", {"name": "worker_pool_status", "arguments": {}})
        payload = json.loads(res["content"][0]["text"])
        self.assertIn("backends", payload)
        self.assertIn("codex", payload["backends"])
        self.assertIn("claude", payload["backends"])

        res2 = srv.dispatch(
            "tools/call",
            {"name": "worker_pool_status", "arguments": {"reset_cooldown": True, "backend": "codex"}},
        )
        payload2 = json.loads(res2["content"][0]["text"])
        self.assertEqual(payload2["cooldowns_cleared"], 1)
        self.assertIsNone(srv.POOL.get_cooldown("codex", "team-a"))

    def test_mcp_initialize_and_tools_list(self):
        init = srv.dispatch("initialize", {"protocolVersion": "2025-06-18"})
        self.assertEqual(init["serverInfo"]["name"], "agy-hands")
        self.assertEqual(init["protocolVersion"], "2025-06-18")
        self.assertIn("tools", init["capabilities"])
        self.assertIn("resources", init["capabilities"])

        tools = srv.dispatch("tools/list", {})["tools"]
        by_name = {t["name"]: t for t in tools}
        self.assertEqual(len(tools), 7)
        self.assertEqual(
            set(by_name),
            {
                "worker_run_task",
                "worker_run_batch",
                "worker_get_result",
                "worker_pool_status",
                "worker_open_dashboard",
                "app_get_dashboard_data",
                "app_manage_pool",
            },
        )

        open_meta = by_name["worker_open_dashboard"]["_meta"]
        self.assertEqual(open_meta["ui"]["resourceUri"], "ui://agy-hands/dashboard.html")
        entry_types = {e["type"] for e in open_meta["com.google.antigravity/ui"]["entrypoints"]}
        self.assertTrue({"aux_pane", "global"}.issubset(entry_types))
        self.assertNotIn("visibility", open_meta["ui"])  # model-visible entry point
        self.assertEqual(by_name["worker_open_dashboard"]["inputSchema"].get("required", []), [])

        for app_tool in ("app_get_dashboard_data", "app_manage_pool"):
            self.assertEqual(by_name[app_tool]["_meta"]["ui"]["visibility"], ["app"], app_tool)
            self.assertEqual(by_name[app_tool]["_meta"]["ui"]["resourceUri"], "ui://agy-hands/dashboard.html")

        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object", t["name"])
        json.dumps(tools)  # must be wire-serializable

    def test_workspace_recovery_lists_completed_runs(self):
        settings = self._make_settings(
            codex_accounts=[
                {"id": "team-b", "label": "Team B", "codex_home": str(self.base / "healthy_b"), "enabled": True},
            ]
        )
        orig_load = srv.load_settings
        srv.load_settings = lambda *_a, **_kw: settings
        try:
            ack = srv.submit("worker_run_task", {"workspace": str(self.ws), "task": "Background check", "backend": "codex"}, background=True)
            self.assertIn("run_id", ack)
            waited = srv.dispatch("tools/call", {"name": "worker_get_result", "arguments": {"run_id": ack["run_id"], "wait_seconds": 15}})
            payload = json.loads(waited["content"][0]["text"])
            self.assertEqual(payload["status"], "completed")

            recovered = srv.dispatch("tools/call", {"name": "worker_get_result", "arguments": {"workspace": str(self.ws)}})
            rec_payload = json.loads(recovered["content"][0]["text"])
            self.assertTrue(any(r["run_id"] == ack["run_id"] for r in rec_payload["runs"]))
        finally:
            srv.load_settings = orig_load

    def test_run_task_records_ledger_in_isolated_file(self):
        ledger_path = self.base / "run_ledger.jsonl"
        orig = os.environ["AGY_HANDS_LEDGER_FILE"]
        os.environ["AGY_HANDS_LEDGER_FILE"] = str(ledger_path)
        try:
            rec = srv.run_task(
                workspace=str(self.ws),
                task="Inspect repo",
                backend="codex",
                sandbox="read-only",
                settings_override=self._make_settings(),
            )
        finally:
            os.environ["AGY_HANDS_LEDGER_FILE"] = orig
        self.assertEqual(rec["status"], "completed")
        rows = ledger.load_ledger(ledger_path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["backend"], "codex")
        self.assertEqual(rows[0]["account"], "team-b")
        self.assertEqual(rows[0]["failover_count"], 1)
        self.assertEqual(rows[0]["failover_from"], "codex:team-a")
        self.assertEqual(rows[0]["batch_size"], 1)
        self.assertEqual(rows[0]["workspace_name"], "ws")


NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "nested" / "ledger.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def _seed(self):
        records = [
            {  # single-task codex run rescued by a quota failover
                "ts": _iso(NOW - timedelta(hours=1)),
                "backend": "codex",
                "agent": "worker",
                "model": "gpt-5-codex",
                "status": "completed",
                "verification_status": "verified",
                "num_turns": 3,
                "batch_size": 1,
                "failover_count": 1,
                "elapsed_ms": 2000,
                "usage": {"total_tokens": 1000},
            },
            {  # batch-amortized claude run (batch of 4)
                "ts": _iso(NOW - timedelta(hours=2)),
                "backend": "claude",
                "agent": "reviewer",
                "model": "claude-opus-5-5",
                "status": "completed",
                "verification_status": "verify_failed",
                "num_turns": 3,
                "batch_size": 4,
                "failover_count": 0,
                "elapsed_ms": 4000,
                "usage": {"input_tokens": 100, "output_tokens": 50, "total_cost_usd": 0.05},
            },
            {  # failed 1-turn claude run yesterday: offloading costs more than it saves -> clamp to 0
                "ts": _iso(NOW - timedelta(days=1)),
                "backend": "claude",
                "status": "failed",
                "num_turns": 1,
                "batch_size": 1,
                "elapsed_ms": 0,
            },
            {  # outside the 30-day window
                "ts": _iso(NOW - timedelta(days=60)),
                "backend": "codex",
                "status": "completed",
                "num_turns": 10,
            },
        ]
        for rec in records:
            self.assertTrue(ledger.record_task_usage(rec, ledger_file=self.path))
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write("not json\n\n[1, 2]\n")
        return records

    def test_record_and_load_roundtrip_skips_malformed(self):
        records = self._seed()
        loaded = ledger.load_ledger(self.path)
        self.assertEqual(loaded, records)
        self.assertEqual(ledger.load_ledger(Path(self.tmp.name) / "missing.jsonl"), [])
        # Never raises, even for an unwritable target (a directory)
        self.assertFalse(ledger.record_task_usage({"ts": "x"}, ledger_file=self.tmp.name))

    def test_record_uses_env_ledger_file_by_default(self):
        self.assertEqual(ledger.default_ledger_file(), Path(os.environ["AGY_HANDS_LEDGER_FILE"]))
        orig = os.environ["AGY_HANDS_LEDGER_FILE"]
        os.environ["AGY_HANDS_LEDGER_FILE"] = str(self.path)
        try:
            self.assertTrue(ledger.record_task_usage({"ts": _iso(NOW), "backend": "codex"}))
        finally:
            os.environ["AGY_HANDS_LEDGER_FILE"] = orig
        self.assertEqual(len(ledger.load_ledger(self.path)), 1)

    def test_compute_savings_single_and_batch(self):
        # n=3, bs=1: direct = 3*40000 + 3*4000 = 132000; offload = 81000
        self.assertEqual(ledger.compute_savings({"num_turns": 3, "batch_size": 1}), (51000, 1.0, 132000))
        # n=3, bs=4: offload amortized to 81000/4 = 20250
        self.assertEqual(ledger.compute_savings({"num_turns": 3, "batch_size": 4}), (111750, 2.5, 132000))
        # n=1 single: direct 40000 < offload 81000 -> clamped
        self.assertEqual(ledger.compute_savings({"num_turns": 1}), (0, 0.0, 40000))
        # Garbage inputs fall back to safe defaults
        self.assertEqual(ledger.compute_savings({"num_turns": "x", "batch_size": None}), (0, 0.0, 40000))

    def test_summarize_ledger_kpis_breakdown_and_series(self):
        self._seed()
        s = ledger.summarize_ledger(ledger_file=self.path, days=30, now=NOW)
        k = s["kpis"]
        self.assertEqual(s["days"], 30)
        self.assertEqual(s["backend_filter"], "all")
        self.assertEqual(k["total_tasks"], 3)
        self.assertEqual(k["completed_tasks"], 2)
        self.assertEqual(k["failed_tasks"], 1)
        self.assertEqual(k["verified_tasks"], 1)
        self.assertEqual(k["verify_failed_tasks"], 1)
        self.assertEqual(k["verify_pass_rate"], 0.5)
        self.assertEqual(k["failover_events"], 1)
        self.assertEqual(k["failover_saves"], 1)
        self.assertEqual(k["total_saved_input_tokens"], 51000 + 111750)
        self.assertEqual(k["total_saved_turns"], 3.5)
        self.assertEqual(k["avg_saving_ratio"], round(162750 / (132000 + 132000 + 40000), 4))
        self.assertEqual(k["external_tokens_total"], 1150)
        self.assertEqual(k["claude_cost_usd"], 0.05)

        codex, claude = s["by_backend"]["codex"], s["by_backend"]["claude"]
        self.assertEqual((codex["tasks"], codex["completed"], codex["failed"]), (1, 1, 0))
        self.assertEqual(codex["saved_input_tokens"], 51000)
        self.assertEqual(codex["avg_ms"], 2000)
        self.assertEqual(codex["tokens"], 1000)
        self.assertEqual((claude["tasks"], claude["completed"], claude["failed"]), (2, 1, 1))
        self.assertEqual(claude["saved_input_tokens"], 111750)
        self.assertEqual(claude["saved_turns"], 2.5)
        self.assertEqual(claude["avg_ms"], 2000)
        self.assertEqual(claude["cost_usd"], 0.05)
        self.assertNotIn("_ms_total", codex)
        self.assertEqual(set(s["by_agent"]), {"worker", "reviewer"})
        self.assertEqual(s["by_agent"]["worker"]["tasks"], 2)  # missing agent defaults to worker
        self.assertIn("unknown", s["by_model"])

        series = s["daily_series"]
        self.assertEqual(len(series), 30)
        self.assertEqual(series[-1]["date"], NOW.date().isoformat())
        self.assertEqual(series[0]["date"], (NOW - timedelta(days=29)).date().isoformat())
        self.assertEqual([d["date"] for d in series], sorted(d["date"] for d in series))
        today, yesterday = series[-1], series[-2]
        self.assertEqual((today["codex"], today["claude"], today["tasks"], today["failed"]), (1, 1, 2, 0))
        self.assertEqual(today["saved_input_tokens"], 162750)
        self.assertEqual(today["saved_turns"], 3.5)
        self.assertEqual((yesterday["claude"], yesterday["tasks"], yesterday["failed"]), (1, 1, 1))
        self.assertEqual(sum(d["tasks"] for d in series), 3)

        recent = s["recent_runs"]
        self.assertEqual(len(recent), 3)
        self.assertEqual(recent[0]["backend"], "codex")  # newest first
        self.assertEqual(recent[0]["saved_input_tokens"], 51000)

    def test_summarize_ledger_filters_and_all_time(self):
        self._seed()
        only_codex = ledger.summarize_ledger(ledger_file=self.path, days=30, backend_filter="codex", now=NOW)
        self.assertEqual(only_codex["kpis"]["total_tasks"], 1)
        self.assertEqual(only_codex["backend_filter"], "codex")
        self.assertEqual(only_codex["by_backend"]["claude"]["tasks"], 0)

        all_time = ledger.summarize_ledger(ledger_file=self.path, days=0, now=NOW)
        self.assertIsNone(all_time["days"])
        self.assertEqual(all_time["kpis"]["total_tasks"], 4)
        self.assertEqual(len(all_time["daily_series"]), 61)

        empty = ledger.summarize_ledger(records=[], days=7, now=NOW)
        self.assertEqual(empty["kpis"]["total_tasks"], 0)
        self.assertIsNone(empty["kpis"]["verify_pass_rate"])
        self.assertEqual(empty["kpis"]["avg_saving_ratio"], 0.0)
        self.assertEqual(len(empty["daily_series"]), 7)


class DashboardAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.orig_pool = srv.POOL
        srv.POOL = AccountPool(state_file=self.base / "pool_state.json")
        self.orig_ledger_env = os.environ["AGY_HANDS_LEDGER_FILE"]
        self.ledger_path = self.base / "ledger.jsonl"
        os.environ["AGY_HANDS_LEDGER_FILE"] = str(self.ledger_path)
        ledger.record_task_usage(
            {
                "ts": _iso(datetime.now(timezone.utc)),
                "backend": "codex",
                "status": "completed",
                "num_turns": 3,
                "batch_size": 1,
                "failover_count": 1,
            },
            ledger_file=self.ledger_path,
        )

    def tearDown(self):
        os.environ["AGY_HANDS_LEDGER_FILE"] = self.orig_ledger_env
        srv.POOL = self.orig_pool
        self.tmp.cleanup()

    def test_resources_list_and_read_dashboard(self):
        resources = srv.dispatch("resources/list", {})["resources"]
        self.assertEqual(len(resources), 1)
        self.assertEqual(resources[0]["uri"], "ui://agy-hands/dashboard.html")
        self.assertEqual(resources[0]["mimeType"], "text/html;profile=mcp-app")

        contents = srv.dispatch("resources/read", {"uri": "ui://agy-hands/dashboard.html"})["contents"]
        self.assertEqual(len(contents), 1)
        item = contents[0]
        self.assertEqual(item["uri"], "ui://agy-hands/dashboard.html")
        self.assertEqual(item["mimeType"], "text/html;profile=mcp-app")
        html = item["text"]
        self.assertTrue(html.strip())
        self.assertIn("<html", html.lower())
        self.assertNotIn("dashboard bundle missing", html)  # the real built bundle, not the fallback
        external = re.findall(
            r"<script\b[^>]*\bsrc\s*=\s*[\"']?\s*(?:https?:)?//|<link\b[^>]*\bhref\s*=\s*[\"']?\s*(?:https?:)?//",
            html,
            flags=re.IGNORECASE,
        )
        self.assertEqual(external, [], "dashboard must be self-contained (no external script/stylesheet)")
        self.assertNotRegex(html, re.compile(r"@import\s+(url\()?[\"']?https?:", re.IGNORECASE))

        with self.assertRaises(ValueError):
            srv.dispatch("resources/read", {"uri": "ui://agy-hands/nope.html"})

    def test_open_dashboard_returns_content_and_structured_content(self):
        res = srv.dispatch("tools/call", {"name": "worker_open_dashboard", "arguments": {}})
        self.assertFalse(res["isError"])
        self.assertEqual(res["content"][0]["type"], "text")
        self.assertIn("AgyHands v", res["content"][0]["text"])
        sc = res["structuredContent"]
        for key in ("pool", "stats", "roles", "version"):
            self.assertIn(key, sc)
        self.assertEqual(sc["version"], srv.VERSION)
        self.assertEqual(sc["filters"], {"days": 30, "baseline_ctx_k": 40, "backend": "all"})
        self.assertEqual(sc["stats"]["kpis"]["total_tasks"], 1)
        self.assertEqual(sc["stats"]["kpis"]["failover_saves"], 1)
        self.assertEqual(set(sc["roles"]), {"codex", "claude"})
        self.assertEqual(set(sc["roles"]["codex"]), {"worker", "explorer", "reviewer"})
        self.assertEqual(sc["settings_summary"]["ledger_file"], str(self.ledger_path))
        json.dumps(res)  # wire-serializable

    def test_app_get_dashboard_data_with_filters_and_validation(self):
        res = srv.dispatch(
            "tools/call",
            {"name": "app_get_dashboard_data", "arguments": {"days": 7, "baseline_ctx_k": 80, "backend": "claude"}},
        )
        self.assertFalse(res["isError"])
        sc = res["structuredContent"]
        self.assertEqual(sc["stats"]["days"], 7)
        self.assertEqual(sc["stats"]["baseline_ctx_tokens"], 80000)
        self.assertEqual(sc["stats"]["backend_filter"], "claude")
        self.assertEqual(sc["stats"]["kpis"]["total_tasks"], 0)
        self.assertEqual(len(sc["stats"]["daily_series"]), 7)
        for bad in ({"days": 0}, {"days": True}, {"baseline_ctx_k": 5}, {"backend": "gpt"}, {"bogus": 1}):
            with self.assertRaises(ValueError, msg=bad):
                srv.dispatch("tools/call", {"name": "app_get_dashboard_data", "arguments": bad})

    def test_app_manage_pool_reset_cooldown(self):
        srv.POOL.mark_cooldown("codex", "team-a", "429 test", 300)
        srv.POOL.mark_cooldown("claude", "pro-1", "429 test", 300)
        res = srv.dispatch(
            "tools/call",
            {"name": "app_manage_pool", "arguments": {"action": "reset_cooldown", "backend": "codex"}},
        )
        self.assertFalse(res["isError"])
        self.assertIn("Cleared 1", res["content"][0]["text"])
        sc = res["structuredContent"]
        self.assertEqual(sc["action_result"], {"action": "reset_cooldown", "cooldowns_cleared": 1})
        for key in ("pool", "stats", "roles", "version"):
            self.assertIn(key, sc)
        self.assertIsNone(srv.POOL.get_cooldown("codex", "team-a"))
        self.assertIsNotNone(srv.POOL.get_cooldown("claude", "pro-1"))

        res_all = srv.dispatch("tools/call", {"name": "app_manage_pool", "arguments": {"action": "reset_cooldown"}})
        self.assertEqual(res_all["structuredContent"]["action_result"]["cooldowns_cleared"], 1)

        for bad in ({}, {"action": "explode"}, {"action": "reset_cooldown", "backend": "gpt"}, {"action": "reset_cooldown", "x": 1}):
            with self.assertRaises(ValueError, msg=bad):
                srv.dispatch("tools/call", {"name": "app_manage_pool", "arguments": bad})

    def test_app_manage_pool_toggle_cross_fallback_in_isolated_settings(self):
        self.assertTrue(config.USER_SETTINGS_FILE.resolve().is_relative_to(TEST_HOME.resolve()))
        self.assertIs(srv.USER_SETTINGS_FILE, config.USER_SETTINGS_FILE)
        before = bool(config.load_settings().get("cross_backend_fallback", False))
        try:
            res = srv.dispatch("tools/call", {"name": "app_manage_pool", "arguments": {"action": "toggle_cross_fallback"}})
            self.assertEqual(res["structuredContent"]["action_result"]["cross_backend_fallback"], not before)
            self.assertEqual(res["structuredContent"]["pool"]["cross_backend_fallback"], not before)
            res2 = srv.dispatch("tools/call", {"name": "app_manage_pool", "arguments": {"action": "toggle_cross_fallback"}})
            self.assertEqual(res2["structuredContent"]["action_result"]["cross_backend_fallback"], before)
        finally:
            config.USER_SETTINGS_FILE.unlink(missing_ok=True)


class CliStatsTests(unittest.TestCase):
    def test_cli_stats_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ledger_path = tmp_path / "ledger.jsonl"
            ledger.record_task_usage(
                {"ts": _iso(datetime.now(timezone.utc)), "backend": "claude", "status": "completed", "num_turns": 3, "batch_size": 4},
                ledger_file=ledger_path,
            )
            env = {
                **os.environ,
                "AGY_HANDS_HOME": str(tmp_path / "home"),
                "AGY_HANDS_LEDGER_FILE": str(ledger_path),
                "AGY_HANDS_STATE_FILE": str(tmp_path / "pool_state.json"),
                "PYTHONWARNINGS": "error",
            }
            proc = subprocess.run(
                [sys.executable, str(SERVER_DIR / "cli.py"), "stats", "--json", "--days", "7"],
                capture_output=True,
                text=True,
                env=env,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, "")
            data = json.loads(proc.stdout)
            self.assertIn("kpis", data)
            self.assertEqual(data["version"], srv.VERSION)
            self.assertEqual(data["ledger_file"], str(ledger_path))
            self.assertEqual(data["kpis"]["total_tasks"], 1)
            self.assertEqual(data["kpis"]["total_saved_input_tokens"], 111750)
            self.assertEqual(data["kpis"]["total_saved_turns"], 2.5)
            self.assertEqual(len(data["daily_series"]), 7)
            self.assertFalse((tmp_path / "home").exists())  # stats is read-only

            bad = subprocess.run(
                [sys.executable, str(SERVER_DIR / "cli.py"), "stats", "--json", "--baseline-k", "5"],
                capture_output=True,
                text=True,
                env=env,
                timeout=60,
            )
            self.assertEqual(bad.returncode, 2)


if __name__ == "__main__":
    unittest.main()

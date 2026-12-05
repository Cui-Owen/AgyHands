"""Comprehensive stdlib unittest suite for AgyHands."""
from __future__ import annotations

import json
import os
from pathlib import Path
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

import agy_hands_mcp as srv  # noqa: E402
from claude_backend import build_claude_command  # noqa: E402
from pool import AccountPool, is_quota_error, parse_retry_after_seconds  # noqa: E402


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
        tools = srv.dispatch("tools/list", {})["tools"]
        names = {t["name"] for t in tools}
        self.assertEqual(names, {"worker_run_task", "worker_run_batch", "worker_get_result", "worker_pool_status"})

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


if __name__ == "__main__":
    unittest.main()

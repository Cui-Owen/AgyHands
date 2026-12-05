#!/usr/bin/env python3
"""AgyHands companion CLI: diagnostics, multi-account onboarding, cooldown reset, and smoke tests."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from __init__ import VERSION  # noqa: E402
from agy_hands_mcp import POOL, run_task  # noqa: E402
from config import (  # noqa: E402
    PLUGIN_ROOT,
    USER_SETTINGS_FILE,
    find_claude_cli,
    find_codex_cli,
    load_settings,
)
from ledger import default_ledger_file, summarize_ledger  # noqa: E402


def _probe_version(cli: str | None) -> str | None:
    if not cli:
        return None
    try:
        return subprocess.check_output([cli, "--version"], text=True, stderr=subprocess.STDOUT, timeout=8).strip()
    except Exception:
        return "installed (version probe failed)"


def _save_user_account(backend: str, account_id: str, label: str, home_key: str, home_path: str) -> Path:
    USER_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    if USER_SETTINGS_FILE.is_file():
        data = json.loads(USER_SETTINGS_FILE.read_text("utf-8-sig"))
    else:
        data = load_settings()

    sec = data.setdefault(backend, {})
    accounts = sec.setdefault("accounts", [])
    updated = False
    for acc in accounts:
        if isinstance(acc, dict) and acc.get("id") == account_id:
            acc["label"] = label
            acc[home_key] = home_path
            acc["enabled"] = True
            updated = True
            break
    if not updated:
        accounts.append({"id": account_id, "label": label, home_key: home_path, "enabled": True})

    USER_SETTINGS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return USER_SETTINGS_FILE


def cmd_doctor(args) -> int:
    settings = load_settings()
    report = POOL.status_report(settings)
    codex_cli = find_codex_cli(settings)
    claude_cli = find_claude_cli(settings)
    mcp_cfg = PLUGIN_ROOT / "mcp_config.json"

    summary = {
        "version": VERSION,
        "python": sys.version.split()[0],
        "python_ok": sys.version_info >= (3, 11),
        "plugin_root": str(PLUGIN_ROOT),
        "user_settings": str(USER_SETTINGS_FILE),
        "user_settings_exists": USER_SETTINGS_FILE.is_file(),
        "mcp_config_exists": mcp_cfg.is_file(),
        "codex_version": _probe_version(codex_cli),
        "claude_version": _probe_version(claude_cli),
        "pool": report,
    }
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    print(f"=== AgyHands v{VERSION} Doctor ===")
    print(f"Python        : {summary['python']} ({'OK' if summary['python_ok'] else 'NEED 3.11+'})")
    print(f"Plugin Root   : {summary['plugin_root']}")
    print(f"MCP Config    : {'OK' if summary['mcp_config_exists'] else 'MISSING'} ({mcp_cfg})")
    print(f"User Settings : {'FOUND' if summary['user_settings_exists'] else 'using defaults'} ({USER_SETTINGS_FILE})")
    print(f"Default Route : backend={report['default_backend']} | auto_order={' -> '.join(report['auto_order'])} | cross_fallback={report['cross_backend_fallback']}")
    print()

    for b, ver in (("codex", summary["codex_version"]), ("claude", summary["claude_version"])):
        binfo = report["backends"][b]
        status = f"OK ({ver})" if binfo["cli_available"] else "NOT FOUND"
        print(f"[{b.upper()}] CLI: {status}")
        if binfo["cli_path"]:
            print(f"  Path       : {binfo['cli_path']}")
        print(f"  Failover   : {'enabled' if binfo['failover_on_quota'] else 'disabled'} (default cooldown {binfo['cooldown_seconds']}s)")
        for acc in binfo["accounts"]:
            home = acc.get("codex_home") or acc.get("config_dir")
            cd_str = f" [COOLDOWN {acc['cooldown_remaining_seconds']}s]" if acc["state"] == "cooldown" else ""
            auth_str = "auth=OK" if acc["auth_detected"] else "auth=NOT-LOGGED-IN"
            print(f"  - {acc['id']:12s} ({acc['label']}) | {acc['state'].upper()}{cd_str} | {auth_str} | {home}")
        print()

    return 0 if summary["python_ok"] and (bool(codex_cli) or bool(claude_cli)) else 1


def cmd_accounts(args) -> int:
    settings = load_settings()
    report = POOL.status_report(settings)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    for b in ("codex", "claude"):
        print(f"== {b.upper()} Accounts ==")
        for acc in report["backends"][b]["accounts"]:
            home = acc.get("codex_home") or acc.get("config_dir")
            cd = f"cooldown({acc['cooldown_remaining_seconds']}s)" if acc["state"] == "cooldown" else acc["state"]
            print(f"  {acc['id']:14s}  {cd:16s}  {'auth:yes' if acc['auth_detected'] else 'auth:no ':8s}  {acc['label']}  ({home})")
    return 0


def cmd_login_codex(args) -> int:
    settings = load_settings()
    cli = find_codex_cli(settings)
    if not cli:
        print("Error: Codex CLI not found on PATH.", file=sys.stderr)
        return 1
    home_path = Path(args.home or (Path.home() / ".codex-accounts" / args.account_id)).expanduser().resolve()
    home_path.mkdir(parents=True, exist_ok=True)
    # Copy base config.toml if absent so CLI path & preferences stay consistent
    primary_cfg = Path.home() / ".codex" / "config.toml"
    target_cfg = home_path / "config.toml"
    if primary_cfg.is_file() and not target_cfg.is_file():
        target_cfg.write_text(primary_cfg.read_text("utf-8-sig"), encoding="utf-8")

    env = os.environ.copy()
    env["CODEX_HOME"] = str(home_path)
    print(f"Launching official Codex login with CODEX_HOME={home_path} ...")
    rc = subprocess.call([cli, "login"], env=env)
    if rc != 0:
        print(f"Codex login exited with code {rc}", file=sys.stderr)
        return rc
    cfg_file = _save_user_account("codex", args.account_id, args.label or args.account_id, "codex_home", str(home_path))
    print(f"Registered Codex account '{args.account_id}' -> {home_path} in {cfg_file}")
    return 0


def cmd_login_claude(args) -> int:
    settings = load_settings()
    cli = find_claude_cli(settings)
    if not cli:
        print("Error: Claude Code CLI not found on PATH.", file=sys.stderr)
        return 1
    cfg_dir = Path(args.dir or (Path.home() / ".claude-accounts" / args.account_id)).expanduser().resolve()
    cfg_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["CLAUDE_CONFIG_DIR"] = str(cfg_dir)
    print(f"Launching official Claude Code login with CLAUDE_CONFIG_DIR={cfg_dir} ...")
    rc = subprocess.call([cli, "auth", "login"], env=env)
    if rc != 0:
        print(f"Claude login exited with code {rc}", file=sys.stderr)
        return rc
    cfg_file = _save_user_account("claude", args.account_id, args.label or args.account_id, "config_dir", str(cfg_dir))
    print(f"Registered Claude account '{args.account_id}' -> {cfg_dir} in {cfg_file}")
    return 0


def cmd_reset_cooldown(args) -> int:
    n = POOL.reset_cooldown(backend=args.backend, account_id=args.account)
    print(f"Cleared {n} active cooldown(s).")
    return 0


def cmd_test(args) -> int:
    ws = str(Path(args.workspace).expanduser().resolve())
    targets = ["codex", "claude"] if args.backend == "both" else [args.backend]
    rc = 0
    for b in targets:
        print(f"Testing backend={b} (read-only) ...")
        rec = run_task(
            workspace=ws,
            task="Reply with exactly: AGY_HANDS_OK",
            backend=b,
            account=args.account,
            agent="explorer",
            sandbox="read-only",
            reasoning_effort="low",
            timeout_seconds=90,
        )
        ok = rec.get("status") == "completed"
        print(
            f"  status={rec.get('status')} | backend={rec.get('backend')} | account={rec.get('account')} "
            f"| model={rec.get('model')} | elapsed_ms={rec.get('elapsed_ms')}"
        )
        if ok:
            print(f"  reply : {rec.get('full_summary', '')[:120]}")
        else:
            print(f"  error : {rec.get('error')}")
            rc = 1
    return rc


def _fmt_num(n) -> str:
    n = float(n or 0)
    for div, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(n) >= div:
            return f"{n / div:.1f}{suffix}"
    return f"{n:g}"


def cmd_stats(args) -> int:
    if args.days < 0 or not 10 <= args.baseline_k <= 200:
        print("Error: --days must be >= 0 and --baseline-k must be within 10..200", file=sys.stderr)
        return 2
    summary = summarize_ledger(
        days=args.days or None,
        baseline_ctx_tokens=args.baseline_k * 1000,
        backend_filter=None if args.backend == "all" else args.backend,
    )
    summary = {"version": VERSION, "ledger_file": str(default_ledger_file()), **summary}
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    k = summary["kpis"]
    window = f"last {summary['days']} days" if summary["days"] else "all time"
    pass_rate = "n/a" if k["verify_pass_rate"] is None else f"{k['verify_pass_rate'] * 100:.0f}%"
    print(f"=== AgyHands v{VERSION} Usage Stats ({window}, backend={summary['backend_filter']}) ===")
    print(f"Ledger            : {summary['ledger_file']}")
    print(f"Baseline C0       : {args.baseline_k}k tokens (+{summary['delta_per_turn']} per extra Brain turn)")
    print()
    print(f"Tasks offloaded   : {k['total_tasks']} (completed {k['completed_tasks']}, failed {k['failed_tasks']}, blocked {k['blocked_tasks']})")
    print(f"Verification      : {k['verified_tasks']} verified, {k['verify_failed_tasks']} failed (pass rate {pass_rate})")
    print(f"Quota failovers   : {k['failover_saves']} tasks rescued ({k['failover_events']} failover events)")
    print(f"AGY turns saved   : ~{k['total_saved_turns']:g}")
    print(f"AGY input saved   : ~{_fmt_num(k['total_saved_input_tokens'])} tokens ({k['avg_saving_ratio'] * 100:.0f}% of direct-execution estimate)")
    print(f"External tokens   : {_fmt_num(k['external_tokens_total'])} (Claude cost ${k['claude_cost_usd']:.4f})")
    print()
    print("Backend breakdown :")
    for b, info in summary["by_backend"].items():
        print(
            f"  {b:7s} tasks={info['tasks']:<4d} ok={info['completed']:<4d} failed={info['failed']:<4d} "
            f"avg={info['avg_ms'] / 1000:.1f}s tokens={_fmt_num(info['tokens'])} saved={_fmt_num(info['saved_input_tokens'])}"
        )
    runs = summary["recent_runs"][: args.limit]
    print()
    if not runs:
        print("Recent runs       : none recorded yet — dispatch a task via worker_run_task to start the ledger.")
        return 0
    print(f"Recent runs (latest {len(runs)}):")
    for r in runs:
        print(
            f"  {str(r.get('ts', ''))[:19]:19s} {str(r.get('backend')):6s} {str(r.get('account')):12s} "
            f"{str(r.get('status')):9s} turns={r.get('num_turns', 1):<3} saved={_fmt_num(r['saved_input_tokens']):>6s}  "
            f"{str(r.get('task_preview') or '')[:60]}"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agy-hands", description="AgyHands CLI — Antigravity Brain + Codex & Claude Hands")
    p.add_argument("--version", action="version", version=f"agy-hands {VERSION}")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor", help="Check Python, Codex CLI, Claude CLI, accounts, and plugin setup")
    d.add_argument("--json", action="store_true", help="Emit JSON output")
    d.set_defaults(func=cmd_doctor)

    a = sub.add_parser("accounts", help="List configured Codex and Claude accounts and cooldown states")
    a.add_argument("--json", action="store_true", help="Emit JSON output")
    a.set_defaults(func=cmd_accounts)

    lc = sub.add_parser("login-codex", help="Log in an isolated CODEX_HOME account and register it for failover")
    lc.add_argument("account_id", help="Short identifier (e.g. team-b)")
    lc.add_argument("--label", help="Human-readable label (e.g. 'Codex Team B')")
    lc.add_argument("--home", help="Custom CODEX_HOME directory (default: ~/.codex-accounts/<account_id>)")
    lc.set_defaults(func=cmd_login_codex)

    lcl = sub.add_parser("login-claude", help="Log in an isolated CLAUDE_CONFIG_DIR account and register it")
    lcl.add_argument("account_id", help="Short identifier (e.g. claude-work)")
    lcl.add_argument("--label", help="Human-readable label")
    lcl.add_argument("--dir", help="Custom CLAUDE_CONFIG_DIR directory (default: ~/.claude-accounts/<account_id>)")
    lcl.set_defaults(func=cmd_login_claude)

    rc = sub.add_parser("reset-cooldown", help="Clear quota cooldown timers")
    rc.add_argument("--backend", choices=["codex", "claude"], default=None)
    rc.add_argument("--account", default=None)
    rc.set_defaults(func=cmd_reset_cooldown)

    st = sub.add_parser("stats", help="Show offload usage, failovers, and estimated AGY turns/tokens saved")
    st.add_argument("--days", type=int, default=30, help="Window in days (0 = all time; default 30)")
    st.add_argument("--baseline-k", type=int, default=40, help="Assumed AGY Brain context C0 in k tokens (default 40)")
    st.add_argument("--backend", choices=["all", "codex", "claude"], default="all")
    st.add_argument("--limit", type=int, default=10, help="Recent runs to list (default 10)")
    st.add_argument("--json", action="store_true", help="Emit JSON output")
    st.set_defaults(func=cmd_stats)

    t = sub.add_parser("test", help="Run a live read-only smoke test against Codex and/or Claude")
    t.add_argument("--backend", choices=["auto", "codex", "claude", "both"], default="both")
    t.add_argument("--account", default=None)
    t.add_argument("--workspace", default=os.getcwd())
    t.set_defaults(func=cmd_test)

    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

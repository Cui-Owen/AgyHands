"""Persistent JSONL usage ledger and AGY (Antigravity) savings analytics.

Every offloaded task appends one compact JSON line. ``summarize_ledger`` turns the
ledger into KPIs that estimate how many Brain turns / input tokens Antigravity
avoided by delegating multi-turn tool loops to Codex or Claude Code.

Savings model (per record, ``n`` = executor turns, ``bs`` = batch size):

* direct_input  = n * C0 + n*(n-1)/2 * delta   (context re-read on every Brain turn)
* offload_input = (2 * C0 + 1000) / bs          (dispatch + receipt turn, amortized per batch)
* saved_input   = max(0, round(direct_input - offload_input))
* saved_turns   = max(0, round(n - 2/bs, 2))
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import threading

from config import CONCRETE_BACKENDS, USER_HOME_DIR

LEDGER_LOCK = threading.Lock()
MAX_RECENT_RUNS = 40
MAX_SERIES_DAYS = 365
_USAGE_TOKEN_KEYS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)


def default_ledger_file() -> Path:
    """Resolve the ledger path at call time so tests/env overrides always apply."""
    return Path(os.environ.get("AGY_HANDS_LEDGER_FILE") or (USER_HOME_DIR / "usage_ledger.jsonl"))


def record_task_usage(entry: dict, ledger_file: Path | str | None = None) -> bool:
    """Append one compact JSONL record. Never raises; returns False on any failure."""
    try:
        path = Path(ledger_file) if ledger_file else default_ledger_file()
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
        with LEDGER_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
        return True
    except Exception:
        return False


def load_ledger(ledger_file: Path | str | None = None) -> list[dict]:
    """Read all well-formed records; malformed lines are skipped silently."""
    path = Path(ledger_file) if ledger_file else default_ledger_file()
    records: list[dict] = []
    try:
        with LEDGER_LOCK, open(path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    records.append(rec)
    except OSError:
        return []
    return records


def _parse_ts(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def usage_tokens(usage) -> int:
    """Total external-engine tokens for one record (Codex total_tokens or Claude component sum)."""
    if not isinstance(usage, dict) or not usage:
        return 0
    if usage.get("total_tokens") is not None:
        return max(0, _as_int(usage.get("total_tokens")))
    return max(0, sum(_as_int(usage.get(k)) for k in _USAGE_TOKEN_KEYS))


def compute_savings(rec: dict, baseline_ctx_tokens: int = 40000, delta_per_turn: int = 4000) -> tuple[int, float, int]:
    """Return (saved_input_tokens, saved_turns, direct_input_tokens) for one record."""
    n = max(1, _as_int(rec.get("num_turns") or 1, 1))
    bs = max(1, _as_int(rec.get("batch_size") or 1, 1))
    direct_input = n * baseline_ctx_tokens + (n * (n - 1) // 2) * delta_per_turn
    offload_input = (2 * baseline_ctx_tokens + 1000) / bs
    saved_input = max(0, int(round(direct_input - offload_input)))
    saved_turns = max(0.0, round(n - (2.0 / bs), 2))
    return saved_input, saved_turns, direct_input


def _empty_bucket() -> dict:
    return {
        "tasks": 0,
        "completed": 0,
        "failed": 0,
        "tokens": 0,
        "cost_usd": 0.0,
        "saved_input_tokens": 0,
        "saved_turns": 0.0,
        "_ms_total": 0,
    }


def _finish_bucket(bucket: dict) -> dict:
    out = {k: v for k, v in bucket.items() if not k.startswith("_")}
    out["avg_ms"] = round(bucket["_ms_total"] / bucket["tasks"]) if bucket["tasks"] else 0
    out["cost_usd"] = round(bucket["cost_usd"], 4)
    out["saved_turns"] = round(bucket["saved_turns"], 2)
    return out


def summarize_ledger(
    records: list[dict] | None = None,
    *,
    days: int | None = 30,
    baseline_ctx_tokens: int = 40000,
    delta_per_turn: int = 4000,
    backend_filter: str | None = None,
    ledger_file: Path | str | None = None,
    now: datetime | None = None,
) -> dict:
    """Aggregate ledger records into KPIs, breakdowns, a daily series, and recent runs.

    ``days`` <= 0 or None means "all time" (daily series capped at the last 365 days).
    ``backend_filter`` of None/"all" keeps every backend.
    """
    if records is None:
        records = load_ledger(ledger_file)
    now = now or datetime.now(timezone.utc)
    all_time = not days or days <= 0
    cutoff = None if all_time else now - timedelta(days=int(days))
    bfilter = None if backend_filter in (None, "", "all") else backend_filter

    selected: list[tuple[datetime, dict]] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        ts = _parse_ts(rec.get("ts"))
        if ts is None or (cutoff is not None and ts < cutoff):
            continue
        if bfilter and rec.get("backend") != bfilter:
            continue
        selected.append((ts, rec))
    selected.sort(key=lambda pair: pair[0])

    kpis = {
        "total_tasks": len(selected),
        "completed_tasks": 0,
        "failed_tasks": 0,
        "blocked_tasks": 0,
        "verified_tasks": 0,
        "verify_failed_tasks": 0,
        "verify_pass_rate": None,
        "failover_saves": 0,
        "failover_events": 0,
        "total_saved_turns": 0.0,
        "total_saved_input_tokens": 0,
        "avg_saving_ratio": 0.0,
        "external_tokens_total": 0,
        "claude_cost_usd": 0.0,
    }
    by_backend = {b: _empty_bucket() for b in CONCRETE_BACKENDS}
    by_agent: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    daily: dict[str, dict] = {}
    direct_total = 0
    enriched: list[dict] = []

    for ts, rec in selected:
        saved_input, saved_turns, direct_input = compute_savings(rec, baseline_ctx_tokens, delta_per_turn)
        direct_total += direct_input
        status = rec.get("status")
        backend = rec.get("backend")
        tokens = usage_tokens(rec.get("usage"))
        cost = _as_float((rec.get("usage") or {}).get("total_cost_usd")) if isinstance(rec.get("usage"), dict) else 0.0
        failovers = max(0, _as_int(rec.get("failover_count")))

        kpis["completed_tasks"] += status == "completed"
        kpis["failed_tasks"] += status == "failed"
        kpis["blocked_tasks"] += status == "blocked"
        kpis["verified_tasks"] += rec.get("verification_status") == "verified"
        kpis["verify_failed_tasks"] += rec.get("verification_status") == "verify_failed"
        kpis["failover_events"] += failovers
        kpis["failover_saves"] += bool(failovers and status == "completed")
        kpis["total_saved_turns"] += saved_turns
        kpis["total_saved_input_tokens"] += saved_input
        kpis["external_tokens_total"] += tokens
        if backend == "claude":
            kpis["claude_cost_usd"] += cost

        buckets = []
        if backend in by_backend:
            buckets.append(by_backend[backend])
        buckets.append(by_agent.setdefault(str(rec.get("agent") or "worker"), _empty_bucket()))
        buckets.append(by_model.setdefault(str(rec.get("model") or "unknown"), _empty_bucket()))
        for bucket in buckets:
            bucket["tasks"] += 1
            bucket["completed"] += status == "completed"
            bucket["failed"] += status == "failed"
            bucket["tokens"] += tokens
            bucket["cost_usd"] += cost
            bucket["saved_input_tokens"] += saved_input
            bucket["saved_turns"] += saved_turns
            bucket["_ms_total"] += max(0, _as_int(rec.get("elapsed_ms")))

        day = daily.setdefault(ts.date().isoformat(), {"codex": 0, "claude": 0, "failed": 0, "saved_input_tokens": 0, "saved_turns": 0.0})
        if backend in CONCRETE_BACKENDS:
            day[backend] += 1
        day["failed"] += status == "failed"
        day["saved_input_tokens"] += saved_input
        day["saved_turns"] += saved_turns

        enriched.append({**rec, "saved_input_tokens": saved_input, "saved_turns": saved_turns})

    verify_total = kpis["verified_tasks"] + kpis["verify_failed_tasks"]
    if verify_total:
        kpis["verify_pass_rate"] = round(kpis["verified_tasks"] / verify_total, 4)
    kpis["total_saved_turns"] = round(kpis["total_saved_turns"], 2)
    kpis["avg_saving_ratio"] = round(kpis["total_saved_input_tokens"] / direct_total, 4) if direct_total else 0.0
    kpis["claude_cost_usd"] = round(kpis["claude_cost_usd"], 4)

    # Chronological, gap-filled daily series for the active window.
    today = now.date()
    if all_time:
        first = selected[0][0].date() if selected else today
        span = min(MAX_SERIES_DAYS, max(1, (today - first).days + 1))
    else:
        span = min(MAX_SERIES_DAYS, max(1, int(days)))
    daily_series = []
    for offset in range(span - 1, -1, -1):
        d = (today - timedelta(days=offset)).isoformat()
        row = daily.get(d) or {"codex": 0, "claude": 0, "failed": 0, "saved_input_tokens": 0, "saved_turns": 0.0}
        daily_series.append(
            {
                "date": d,
                "codex": row["codex"],
                "claude": row["claude"],
                "tasks": row["codex"] + row["claude"],
                "failed": row["failed"],
                "saved_input_tokens": row["saved_input_tokens"],
                "saved_turns": round(row["saved_turns"], 2),
            }
        )

    return {
        "days": None if all_time else int(days),
        "baseline_ctx_tokens": baseline_ctx_tokens,
        "delta_per_turn": delta_per_turn,
        "backend_filter": bfilter or "all",
        "kpis": kpis,
        "by_backend": {b: _finish_bucket(v) for b, v in by_backend.items()},
        "by_agent": {k: _finish_bucket(v) for k, v in sorted(by_agent.items())},
        "by_model": {k: _finish_bucket(v) for k, v in sorted(by_model.items())},
        "daily_series": daily_series,
        "recent_runs": list(reversed(enriched[-MAX_RECENT_RUNS:])),
    }

"""Multi-account pool manager, quota/429 detection, and cooldown persistence."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import time

from config import CONCRETE_BACKENDS, USER_HOME_DIR, find_claude_cli, find_codex_cli

QUOTA_PATTERNS = re.compile(
    r"(?:"
    r"usage[ _-]?limit"
    r"|rate[ _-]?limit"
    r"|insufficient[ _-]?quota"
    r"|quota[ _-]?(?:exceeded|exhausted|limit|reached)"
    r"|too many requests"
    r"|\b429\b"
    r"|hit your (?:5[- ]?hour|weekly|daily|usage|message)? ?limit"
    r"|limit reached"
    r"|credit[s]? (?:exhausted|depleted|insufficient)"
    r"|out of (?:credits|usage|quota)"
    r"|overloaded_error"
    r")",
    re.I,
)

DURATION_UNIT_SECONDS = {
    "s": 1,
    "sec": 1,
    "secs": 1,
    "second": 1,
    "seconds": 1,
    "m": 60,
    "min": 60,
    "mins": 60,
    "minute": 60,
    "minutes": 60,
    "h": 3600,
    "hr": 3600,
    "hrs": 3600,
    "hour": 3600,
    "hours": 3600,
    "d": 86400,
    "day": 86400,
    "days": 86400,
}


def is_quota_error(text: str | None, api_status: int | None = None) -> bool:
    if api_status == 429:
        return True
    if not text:
        return False
    return bool(QUOTA_PATTERNS.search(str(text)))


def parse_retry_after_seconds(text: str | None, default_seconds: int = 1800) -> int:
    """Extract a bounded cooldown duration in seconds from provider error text."""
    if not text:
        return max(30, int(default_seconds))
    s = str(text)

    # Pattern 1: compound durations like "1h 20m", "2 hours 15 minutes", "in 45 minutes", "after 90s"
    hint_m = re.search(
        r"(?:try again|retry|resets?|available|wait)\s*(?:in|after)?\s*"
        r"((?:\d+\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\s*,?\s*)+)",
        s,
        re.I,
    )
    if hint_m:
        total = 0
        for num, unit in re.findall(
            r"(\d+)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)",
            hint_m.group(1),
            re.I,
        ):
            total += int(num) * DURATION_UNIT_SECONDS[unit.lower()]
        if total > 0:
            return max(30, min(total, 86400))

    # Pattern 2: ISO-8601 UTC timestamp like 2026-12-06T04:00:00Z
    iso_m = re.search(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))", s)
    if iso_m:
        try:
            raw_iso = iso_m.group(1).replace("Z", "+00:00")
            dt = datetime.fromisoformat(raw_iso)
            delta = int(dt.timestamp() - time.time())
            if 30 <= delta <= 86400:
                return delta
        except Exception:
            pass

    return max(30, int(default_seconds))


class AccountPool:
    """Thread-safe multi-account registry with cooldown persistence and failover history."""

    def __init__(self, state_file: Path | None = None):
        env_state = os.environ.get("AGY_HANDS_STATE_FILE")
        self.state_file = state_file or (Path(env_state) if env_state else (USER_HOME_DIR / "pool_state.json"))
        self._lock = threading.Lock()
        self._cooldowns: dict[str, dict] = {}
        self._history: list[dict] = []
        self._load_state()

    def _key(self, backend: str, account_id: str) -> str:
        return f"{backend}:{account_id}"

    def _load_state(self) -> None:
        if not self.state_file.is_file():
            return
        try:
            data = json.loads(self.state_file.read_text("utf-8"))
            if isinstance(data, dict):
                raw_cd = data.get("cooldowns")
                if isinstance(raw_cd, dict):
                    now = time.time()
                    self._cooldowns = {
                        k: v
                        for k, v in raw_cd.items()
                        if isinstance(v, dict) and float(v.get("until", 0)) > now
                    }
                raw_hist = data.get("history")
                if isinstance(raw_hist, list):
                    self._history = raw_hist[-50:]
        except Exception:
            pass

    def _save_state_locked(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "updated_at": round(time.time(), 2),
                "cooldowns": self._cooldowns,
                "history": self._history[-50:],
            }
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.state_file)
        except Exception:
            pass

    def mark_cooldown(self, backend: str, account_id: str, reason: str, duration_seconds: int) -> dict:
        now = time.time()
        until = now + max(30, int(duration_seconds))
        entry = {
            "backend": backend,
            "account_id": account_id,
            "reason": str(reason)[:240],
            "marked_at": round(now, 2),
            "until": round(until, 2),
            "duration_seconds": max(30, int(duration_seconds)),
        }
        with self._lock:
            self._cooldowns[self._key(backend, account_id)] = entry
            self._history.append(
                {
                    "event": "cooldown",
                    "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "backend": backend,
                    "account_id": account_id,
                    "duration_seconds": entry["duration_seconds"],
                    "reason": entry["reason"],
                }
            )
            self._history = self._history[-50:]
            self._save_state_locked()
        return entry

    def record_failover(self, from_backend: str, from_account: str, to_backend: str, to_account: str, reason: str) -> None:
        with self._lock:
            self._history.append(
                {
                    "event": "failover",
                    "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "from": f"{from_backend}:{from_account}",
                    "to": f"{to_backend}:{to_account}",
                    "reason": str(reason)[:200],
                }
            )
            self._history = self._history[-50:]
            self._save_state_locked()

    def get_cooldown(self, backend: str, account_id: str) -> dict | None:
        now = time.time()
        key = self._key(backend, account_id)
        with self._lock:
            entry = self._cooldowns.get(key)
            if not entry:
                return None
            if float(entry.get("until", 0)) <= now:
                self._cooldowns.pop(key, None)
                self._save_state_locked()
                return None
            remaining = max(0, round(float(entry["until"]) - now))
            return {**entry, "remaining_seconds": remaining}

    def reset_cooldown(self, backend: str | None = None, account_id: str | None = None) -> int:
        with self._lock:
            if backend is None and account_id is None:
                n = len(self._cooldowns)
                self._cooldowns.clear()
                self._save_state_locked()
                return n
            removed = 0
            for k in list(self._cooldowns.keys()):
                b, a = k.split(":", 1)
                if (backend is None or b == backend) and (account_id is None or a == account_id):
                    self._cooldowns.pop(k, None)
                    removed += 1
            if removed:
                self._save_state_locked()
            return removed

    def backend_available(self, backend: str, settings: dict) -> bool:
        if backend == "codex":
            return bool(find_codex_cli(settings))
        if backend == "claude":
            return bool(find_claude_cli(settings))
        return False

    def build_candidates(
        self,
        *,
        requested_backend: str,
        preferred_account: str | None,
        allow_fallback: bool | None,
        settings: dict,
    ) -> list[tuple[str, dict, dict | None]]:
        """Return ordered (backend, account, cooldown_or_none) candidates.

        Healthy accounts come first in configured order; cooling-down accounts are
        excluded unless every candidate is in cooldown (in which case none are returned
        and callers can inspect cooldown details cleanly).
        """
        eff_backend = requested_backend or settings.get("default_backend", "auto")
        if eff_backend == "auto":
            backends = list(settings.get("auto_order") or ["codex", "claude"])
        else:
            backends = [eff_backend]
            cross = settings.get("cross_backend_fallback", False) if allow_fallback is None else bool(allow_fallback)
            if cross and not preferred_account:
                for b in settings.get("auto_order") or CONCRETE_BACKENDS:
                    if b not in backends:
                        backends.append(b)

        candidates: list[tuple[str, dict, dict | None]] = []
        for idx, b in enumerate(backends):
            if not self.backend_available(b, settings):
                continue
            sec = settings.get(b) or {}
            accounts = [a for a in sec.get("accounts", []) if a.get("enabled", True)]
            if preferred_account and idx == 0:
                matched = [a for a in accounts if a["id"] == preferred_account]
                if not matched:
                    raise ValueError(f"account '{preferred_account}' not found in '{b}' settings")
                if sec.get("failover_on_quota", True) and allow_fallback is not False:
                    others = [a for a in accounts if a["id"] != preferred_account]
                    accounts = matched + others
                else:
                    accounts = matched
            for acc in accounts:
                cd = self.get_cooldown(b, acc["id"])
                candidates.append((b, acc, cd))
        return candidates

    def status_report(self, settings: dict) -> dict:
        report: dict = {
            "default_backend": settings.get("default_backend", "auto"),
            "auto_order": settings.get("auto_order", ["codex", "claude"]),
            "cross_backend_fallback": bool(settings.get("cross_backend_fallback", False)),
            "backends": {},
        }
        for b, home_key, cli_finder in (
            ("codex", "codex_home", find_codex_cli),
            ("claude", "config_dir", find_claude_cli),
        ):
            cli = cli_finder(settings)
            sec = settings.get(b) or {}
            acc_rows = []
            for acc in sec.get("accounts", []):
                home_dir = acc.get(home_key)
                cd = self.get_cooldown(b, acc["id"])
                auth_present = False
                if home_dir:
                    p = Path(home_dir)
                    if b == "codex":
                        auth_present = (p / "auth.json").is_file()
                    else:
                        auth_present = p.is_dir() and (
                            (p / ".credentials.json").is_file()
                            or (p / "settings.json").is_file()
                            or (Path.home() / ".claude.json").is_file()
                        )
                acc_rows.append(
                    {
                        "id": acc["id"],
                        "label": acc.get("label", acc["id"]),
                        home_key: home_dir,
                        "enabled": bool(acc.get("enabled", True)),
                        "home_exists": bool(home_dir and Path(home_dir).is_dir()),
                        "auth_detected": auth_present,
                        "state": "cooldown" if cd else ("ready" if acc.get("enabled", True) else "disabled"),
                        "cooldown_remaining_seconds": cd["remaining_seconds"] if cd else 0,
                        "cooldown_reason": cd["reason"] if cd else None,
                    }
                )
            report["backends"][b] = {
                "cli_path": cli,
                "cli_available": bool(cli),
                "failover_on_quota": bool(sec.get("failover_on_quota", True)),
                "cooldown_seconds": int(sec.get("cooldown_seconds", 1800)),
                "accounts": acc_rows,
            }
        with self._lock:
            report["recent_events"] = list(self._history[-10:])
        return report

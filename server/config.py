"""Configuration, CLI discovery, role profiles, and safe process utilities."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
import tomllib

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SETTINGS_FILE = PLUGIN_ROOT / "settings.json"
USER_HOME_DIR = Path(os.environ.get("AGY_HANDS_HOME") or (Path.home() / ".agy-hands"))
USER_SETTINGS_FILE = USER_HOME_DIR / "settings.json"

BACKENDS = ("auto", "codex", "claude")
CONCRETE_BACKENDS = ("codex", "claude")
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
SPEED_TIERS = {"standard": "default", "fast": "priority", "ultrafast": "ultrafast"}
SANDBOXES = ("danger-full-access", "workspace-write", "read-only")
SANDBOX_TYPE_MAP = {
    "readOnly": "read-only",
    "workspaceWrite": "workspace-write",
    "dangerFullAccess": "danger-full-access",
}

DEFAULT_SETTINGS = {
    "default_backend": "auto",
    "auto_order": ["codex", "claude"],
    "cross_backend_fallback": False,
    "defaults_from": "worker",
    "codex": {
        "cli_path": None,
        "model": None,
        "reasoning_effort": None,
        "speed": None,
        "cooldown_seconds": 1800,
        "failover_on_quota": True,
        "accounts": [
            {"id": "default", "label": "Primary Codex", "codex_home": "~/.codex"}
        ],
    },
    "claude": {
        "cli_path": None,
        "model": None,
        "reasoning_effort": None,
        "strict_mcp_config": True,
        "no_chrome": True,
        "cooldown_seconds": 1800,
        "failover_on_quota": True,
        "accounts": [
            {"id": "default", "label": "Primary Claude", "config_dir": "~/.claude"}
        ],
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def expand_path(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    return str(Path(os.path.expandvars(raw)).expanduser().resolve())


def load_settings(settings_path: Path | None = None) -> dict:
    settings = copy.deepcopy(DEFAULT_SETTINGS)
    candidates = [SETTINGS_FILE, USER_SETTINGS_FILE]
    if settings_path is not None:
        candidates = [settings_path]
    elif os.environ.get("AGY_HANDS_SETTINGS"):
        candidates.append(Path(os.environ["AGY_HANDS_SETTINGS"]).expanduser())

    for path in candidates:
        if path and path.is_file():
            try:
                loaded = json.loads(path.read_text("utf-8-sig"))
                if isinstance(loaded, dict):
                    settings = _deep_merge(settings, loaded)
            except Exception:
                continue

    # Normalize accounts list for each concrete backend
    for backend, home_key, default_home in (
        ("codex", "codex_home", "~/.codex"),
        ("claude", "config_dir", "~/.claude"),
    ):
        section = settings.setdefault(backend, {})
        raw_accounts = section.get("accounts")
        if not isinstance(raw_accounts, list) or not raw_accounts:
            raw_accounts = [{"id": "default", "label": f"Primary {backend.title()}", home_key: default_home}]
        normalized = []
        seen_ids = set()
        for idx, item in enumerate(raw_accounts):
            if not isinstance(item, dict):
                continue
            acc_id = str(item.get("id") or f"{backend}-{idx + 1}").strip()
            if not acc_id or acc_id in seen_ids:
                continue
            seen_ids.add(acc_id)
            home_raw = item.get(home_key)
            normalized.append(
                {
                    "id": acc_id,
                    "label": str(item.get("label") or acc_id),
                    home_key: expand_path(home_raw) if home_raw else expand_path(default_home),
                    "enabled": bool(item.get("enabled", True)),
                    "model": item.get("model"),
                }
            )
        if not normalized:
            normalized = [
                {
                    "id": "default",
                    "label": f"Primary {backend.title()}",
                    home_key: expand_path(default_home),
                    "enabled": True,
                    "model": None,
                }
            ]
        section["accounts"] = normalized

    order = settings.get("auto_order")
    if not isinstance(order, list):
        order = ["codex", "claude"]
    settings["auto_order"] = [b for b in order if b in CONCRETE_BACKENDS] or ["codex", "claude"]
    return settings


def validate_workspace(raw_path: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("workspace must be a non-empty absolute directory path")
    path = Path(raw_path.strip())
    if not path.is_absolute():
        raise ValueError("workspace must be an absolute path")
    if not path.exists() or not path.is_dir():
        raise ValueError(f"workspace directory does not exist: {raw_path}")
    resolved = path.resolve()
    if resolved.parent == resolved:
        raise ValueError("filesystem root cannot be used as workspace")
    return resolved


def _common_extra_bins() -> list[str]:
    home = Path.home()
    return [
        str(home / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(home / ".npm-global" / "bin"),
    ]


def _which_with_fallbacks(names: tuple[str, ...]) -> str | None:
    for name in names:
        hit = shutil.which(name)
        if hit:
            return hit
    for directory in _common_extra_bins():
        for name in names:
            cand = Path(directory) / name
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
    return None


def find_codex_cli(settings: dict | None = None, codex_home: str | None = None) -> str | None:
    if settings:
        explicit = (settings.get("codex") or {}).get("cli_path")
        if explicit and Path(explicit).expanduser().is_file():
            return str(Path(explicit).expanduser())

    homes = []
    if codex_home:
        homes.append(Path(codex_home))
    env_home = os.environ.get("CODEX_HOME")
    if env_home:
        homes.append(Path(env_home))
    homes.append(Path.home() / ".codex")

    for home in homes:
        cfg = home / "config.toml"
        if cfg.is_file():
            try:
                m = re.search(
                    r"CODEX_CLI_PATH\s*=\s*['\"]([^'\"]+)['\"]",
                    cfg.read_text("utf-8-sig", errors="replace"),
                    re.I,
                )
                if m and Path(m[1]).is_file():
                    return m[1]
            except OSError:
                pass
    return _which_with_fallbacks(("codex.exe", "codex.cmd", "codex"))


def find_claude_cli(settings: dict | None = None) -> str | None:
    if settings:
        explicit = (settings.get("claude") or {}).get("cli_path")
        if explicit and Path(explicit).expanduser().is_file():
            return str(Path(explicit).expanduser())
    env_path = os.environ.get("CLAUDE_CLI_PATH")
    if env_path and Path(env_path).expanduser().is_file():
        return str(Path(env_path).expanduser())
    return _which_with_fallbacks(("claude.exe", "claude.cmd", "claude"))


def load_agent_profile(agent_name: str, codex_home: str | None = None) -> dict:
    if not isinstance(agent_name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", agent_name):
        raise ValueError("invalid agent name format")

    search_dirs = [
        USER_HOME_DIR / "agents",
    ]
    if codex_home:
        search_dirs.append(Path(codex_home) / "agents")
    env_codex = os.environ.get("CODEX_HOME")
    if env_codex:
        search_dirs.append(Path(env_codex) / "agents")
    search_dirs.append(Path.home() / ".codex" / "agents")
    search_dirs.append(PLUGIN_ROOT / "examples" / "agents")

    for d in search_dirs:
        agent_file = d / f"{agent_name}.toml"
        if agent_file.is_file():
            return tomllib.loads(agent_file.read_text("utf-8-sig"))

    if agent_name == "worker":
        return {}
    raise ValueError(f"role profile not found for agent '{agent_name}'")


def normalize_sandbox(value, fallback: str = "unknown") -> str:
    if isinstance(value, str) and value in SANDBOXES:
        return value
    if isinstance(value, dict):
        return SANDBOX_TYPE_MAP.get(value.get("type"), fallback)
    return fallback


def resolve_execution_config(
    *,
    backend: str,
    agent_name: str,
    sandbox: str | None,
    model: str | None,
    effort: str | None,
    speed: str | None,
    settings: dict,
    account: dict | None = None,
) -> tuple[dict, str | None, str, str]:
    codex_home = (account or {}).get("codex_home") if backend == "codex" else None
    use_profile = settings.get("defaults_from") == "worker" or agent_name != "worker"
    profile = load_agent_profile(agent_name, codex_home=codex_home) if use_profile else {}
    sec = settings.get(backend) or {}

    eff_model = model
    if eff_model is None and account and account.get("model"):
        eff_model = account.get("model")
    if eff_model is None:
        eff_model = sec.get("model")
    if eff_model is None:
        eff_model = profile.get("claude_model") if backend == "claude" else profile.get("model")

    eff_effort = effort if effort is not None else sec.get("reasoning_effort")
    if eff_effort is None:
        eff_effort = profile.get("model_reasoning_effort")

    eff_speed = speed if speed is not None else sec.get("speed")
    if eff_speed is None and backend == "codex":
        tier = profile.get("service_tier")
        eff_speed = {"default": "standard", "priority": "fast"}.get(tier, tier)

    prof_sb = profile.get("sandbox_mode", "workspace-write")
    eff_sandbox = sandbox if sandbox is not None else prof_sb
    if eff_sandbox not in SANDBOXES:
        raise ValueError("sandbox must be one of: " + ", ".join(SANDBOXES))

    if eff_model is not None:
        if not isinstance(eff_model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}", eff_model):
            raise ValueError("invalid model identifier")
    if eff_effort is not None and eff_effort not in EFFORTS:
        raise ValueError("reasoning_effort must be one of: " + ", ".join(EFFORTS))
    if eff_speed is not None and (not isinstance(eff_speed, str) or eff_speed not in SPEED_TIERS):
        raise ValueError("speed must be one of: " + ", ".join(SPEED_TIERS))

    exec_opts = {
        "model": eff_model,
        "effort": eff_effort,
        "service_tier": SPEED_TIERS[eff_speed] if (backend == "codex" and eff_speed is not None) else None,
    }
    dev_instructions = str(profile.get("developer_instructions") or "").strip()
    return exec_opts, eff_speed, eff_sandbox, dev_instructions


def diagnostic(log: str | None) -> str:
    patterns = [
        ("read_only_fs", r"read-only file system|EROFS"),
        ("quota_or_auth", r"unauthorized|quota|usage limit|rate[ _-]?limit|429|too many requests|hit your limit|credit.*exhaust|please log in|not logged in"),
        ("permission_denied", r"access is denied|permission denied|os error 5|EPERM|EACCES"),
        ("network", r"connect|transport|dns|network|proxy|TLS|ECONNRESET"),
        ("cli_not_found", r"cannot find|not recognized|not found|No such file"),
        ("sandbox_or_config", r"sandbox|config|provisioning"),
        ("session_not_found", r"no session|session.*not found|could not find session|thread.*not found|no conversation found"),
    ]
    return next((label for label, pattern in patterns if re.search(pattern, log or "", re.I)), "unknown")


def kill_process_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt" and proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait(timeout=5)
    except Exception:
        pass


def capture(
    cmd: list[str],
    ws: Path | str,
    seconds: float,
    *,
    tail: bool = False,
    limit: int = 65536,
    stderr=subprocess.DEVNULL,
    env: dict | None = None,
) -> tuple[int, bytes, bool]:
    """Run a subprocess with a strict timeout even if grandchildren inherit stdout."""
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(
            cmd,
            cwd=ws,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=stderr,
            env=env,
            start_new_session=os.name == "posix",
        )
        try:
            proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            kill_process_tree(proc)
            raise
        size = out.seek(0, os.SEEK_END)
        out.seek(max(0, size - limit) if tail else 0)
        return proc.returncode, out.read(limit), size > limit


def _parse_git_porcelain_z(raw_bytes: bytes) -> list[tuple[str, str]]:
    tokens = raw_bytes.split(b"\x00")
    entries = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if len(tok) < 4:
            continue
        code = tok[:2].decode("ascii", "replace")
        path1 = tok[3:].decode("utf-8", "replace")
        if code[0] in ("R", "C") and i < len(tokens):
            i += 1
        entries.append((code, path1))
    return entries


def observe_git(ws: Path, deadline: float) -> dict:
    git = shutil.which("git")
    seconds = min(3.0, deadline - time.monotonic())
    if git and seconds > 0:
        try:
            rc, raw, truncated = capture(
                [git, "--no-optional-locks", "status", "--porcelain", "-z"],
                ws,
                seconds,
            )
            if rc == 0:
                if truncated:
                    raw = raw[: raw.rfind(b"\x00") + 1]
                return {
                    "workspace_git_changed_files": [p for _, p in _parse_git_porcelain_z(raw)],
                    "git_status_truncated": truncated,
                }
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {"git_status_unavailable": True}


def run_verify_cmd(ws: Path, verify_cmd: str, remaining_seconds: float) -> tuple[str, int, str]:
    if remaining_seconds <= 0:
        return "verify_failed", -1, "verification deadline reached"
    shell_cmd = (
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            verify_cmd + "\nif (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE }; exit 1 }",
        ]
        if os.name == "nt"
        else ["sh", "-c", verify_cmd]
    )
    try:
        rc, raw, _ = capture(
            shell_cmd,
            ws,
            remaining_seconds,
            tail=True,
            limit=8192,
            stderr=subprocess.STDOUT,
        )
    except subprocess.TimeoutExpired:
        return "verify_failed", -1, "verification timed out"
    tail_out = "\n".join(raw.decode("utf-8", "replace").splitlines()[-25:])[-1200:]
    return ("verified" if rc == 0 else "verify_failed"), rc, tail_out

#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${AGY_HANDS_REPO:-https://github.com/Cui-Owen/AgyHands.git}"
PLUGIN_DIR="${AGY_HANDS_PLUGIN_DIR:-$HOME/.gemini/config/plugins/agy-hands}"
BIN_DIR="$HOME/.local/bin"
COPY_AGENTS=0
RUN_TESTS=1
FROM_LOCAL=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-agents) COPY_AGENTS=1; shift ;;
    --skip-tests)  RUN_TESTS=0; shift ;;
    --from-local)  FROM_LOCAL="$2"; shift 2 ;;
    -h|--help)
      cat <<'USAGE'
Usage: install.sh [OPTIONS]
  --with-agents       Copy unified worker/explorer/reviewer templates into ~/.agy-hands/agents/
  --skip-tests        Skip unittest verification after install
  --from-local <dir>  Install from a local checkout instead of cloning from GitHub
USAGE
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

find_python311() {
  local candidates=()
  for p in /opt/homebrew/bin/python3 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 \
           /usr/local/bin/python3 "$HOME/.local/bin/python3.12" "$HOME/.local/bin/python3.11" "$(command -v python3 2>/dev/null || true)"; do
    [[ -n "$p" && -x "$p" ]] && candidates+=("$p")
  done
  for py in "${candidates[@]}"; do
    if "$py" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      echo "$py"
      return 0
    fi
  done
  return 1
}

PYTHON_BIN="$(find_python311 || true)"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "Error: Python 3.11+ is required (tomllib). Install via Homebrew (`brew install python`) or uv." >&2
  exit 1
fi

echo "==> Using Python: $PYTHON_BIN ($("$PYTHON_BIN" --version))"
mkdir -p "$(dirname "$PLUGIN_DIR")" "$BIN_DIR"

if [[ -n "$FROM_LOCAL" ]]; then
  SRC_DIR="$(cd "$FROM_LOCAL" && pwd)"
  if [[ "$SRC_DIR" != "$PLUGIN_DIR" ]]; then
    echo "==> Syncing from local checkout: $SRC_DIR -> $PLUGIN_DIR"
    rm -rf "$PLUGIN_DIR"
    mkdir -p "$PLUGIN_DIR"
    tar -C "$SRC_DIR" --exclude='.git' --exclude='__pycache__' --exclude='mcp_config.json' --exclude='node_modules' --exclude='ui-src/node_modules' -cf - . | tar -C "$PLUGIN_DIR" -xf -
  fi
else
  if [[ -d "$PLUGIN_DIR/.git" ]]; then
    echo "==> Updating existing installation in $PLUGIN_DIR"
    git -C "$PLUGIN_DIR" pull --ff-only
  elif [[ -d "$PLUGIN_DIR" ]]; then
    echo "==> Refreshing existing directory $PLUGIN_DIR"
    rm -rf "$PLUGIN_DIR"
    git clone "$REPO_URL" "$PLUGIN_DIR"
  else
    echo "==> Cloning $REPO_URL -> $PLUGIN_DIR"
    git clone "$REPO_URL" "$PLUGIN_DIR"
  fi
fi

echo "==> Generating $PLUGIN_DIR/mcp_config.json (timeoutSeconds=600)"
cat > "$PLUGIN_DIR/mcp_config.json" <<EOF
{
  "mcpServers": {
    "agy-hands": {
      "command": "$PYTHON_BIN",
      "args": [
        "-B",
        "$PLUGIN_DIR/server/agy_hands_mcp.py"
      ],
      "timeoutSeconds": 600
    }
  }
}
EOF

echo "==> Installing CLI shim at $BIN_DIR/agy-hands"
cat > "$BIN_DIR/agy-hands" <<EOF
#!/usr/bin/env bash
exec "$PYTHON_BIN" -B "$PLUGIN_DIR/server/cli.py" "\$@"
EOF
chmod +x "$BIN_DIR/agy-hands"

if [[ "$COPY_AGENTS" -eq 1 ]]; then
  mkdir -p "$HOME/.agy-hands/agents"
  cp -n "$PLUGIN_DIR"/examples/agents/*.toml "$HOME/.agy-hands/agents/" || true
  echo "==> Copied role templates into $HOME/.agy-hands/agents/"
fi

if [[ "$RUN_TESTS" -eq 1 ]]; then
  echo "==> Running unit tests..."
  (cd "$PLUGIN_DIR" && "$PYTHON_BIN" -m unittest discover -s tests -v)
fi

echo
echo "==> Running environment check..."
"$BIN_DIR/agy-hands" doctor || true

cat <<'DONE'

AgyHands installation complete!
Next steps:
  1. Open Antigravity -> Customizations / Plugins -> enable "AgyHands".
  2. (Optional) Add a second Codex account for automatic quota failover:
       agy-hands login-codex team-b --label "Codex Team B"
  3. Verify live connectivity:
       agy-hands test --backend both
DONE

#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT=
BIN_DIR="$HOME/.local/bin"
LABEL=
INSTALL_SERVICE=false
ADD_TO_PATH=false
OPEN_ACCESSIBILITY=true

usage() {
  cat <<'EOF'
Usage: install.sh [options]

Install the Gemini Desktop bridge scripts, MCP server, and CLI wrapper locally
without overwriting any existing pairs.json, bridge_config.json, ledger.json,
or queue directories.

Options:
  --root <dir>        Bridge runtime root (default: ~/.local/share/gemini-task-bridge, or the existing legacy root)
  --bin-dir <dir>     CLI wrapper directory (default: ~/.local/bin)
  --label <label>     LaunchAgent label (default: the existing label for this root, or io.gemini-task-bridge.daemon)
  --install-service   Also install and start the macOS LaunchAgent daemon
  --add-to-path       Add ~/.local/bin to ~/.zshrc if it is missing from PATH
  --no-open           Skip opening macOS Accessibility settings and Finder
  -h, --help          Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --root)
      [[ $# -ge 2 && -n "$2" ]] || { echo "Error: --root requires an argument" >&2; exit 2; }
      ROOT="$2"
      shift 2
      ;;
    --bin-dir)
      [[ $# -ge 2 ]] || { echo "Error: --bin-dir requires an argument" >&2; exit 2; }
      BIN_DIR="$2"
      shift 2
      ;;
    --label)
      [[ $# -ge 2 && -n "$2" ]] || { echo "Error: --label requires an argument" >&2; exit 2; }
      LABEL="$2"
      shift 2
      ;;
    --install-service)
      INSTALL_SERVICE=true
      shift
      ;;
    --add-to-path)
      ADD_TO_PATH=true
      shift
      ;;
    --no-open)
      OPEN_ACCESSIBILITY=false
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

SCRIPTS=(error_catalog.py control_plane.py gemini_task_bridge.py bridge_ax.py chat_image.py mcp_server.py)
for f in "${SCRIPTS[@]}"; do
  if [[ ! -f "$SCRIPT_DIR/$f" ]]; then
    echo "Error: bundled bridge script not found: $SCRIPT_DIR/$f" >&2
    exit 1
  fi
done

PY_BIN="$(command -v python3 || true)"
if [[ -z "$PY_BIN" && -x /usr/bin/python3 ]]; then
  PY_BIN="/usr/bin/python3"
fi
if [[ -z "$PY_BIN" ]]; then
  echo "Error: python3 (3.9+) is required but was not found" >&2
  exit 1
fi

"$PY_BIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || {
  echo "Error: Python 3.9+ is required (found $("$PY_BIN" --version 2>&1))" >&2
  exit 1
}

# Keep installer and CLI defaults in sync without duplicating their lookup rules.
bridge_python() {
  "$PY_BIN" -B -c "import sys; sys.path.insert(0, sys.argv.pop(1)); import gemini_task_bridge as tb; $1" "$SCRIPT_DIR" "${@:2}"
}

ROOT="${ROOT:-$(bridge_python 'print(tb.resolve_default_root())')}"
LABEL="${LABEL:-$(bridge_python 'print(tb.resolve_default_label(tb.Path(sys.argv[1])))' "$ROOT")}"
if [[ ! "$LABEL" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || [[ "$LABEL" == *".."* ]]; then
  echo "Error: invalid LaunchAgent label: $LABEL" >&2
  exit 2
fi

mkdir -p "$ROOT" "$BIN_DIR"
chmod 700 "$ROOT"

# Atomic temp-file + chmod + mv install so running processes never read partially copied files
for f in "${SCRIPTS[@]}" t3_gemini_bridge.py; do
  src="$f"
  if [[ "$f" == "t3_gemini_bridge.py" ]]; then
    src="gemini_task_bridge.py"
  fi
  TMP_F="$ROOT/.${f}.tmp.$$"
  cp "$SCRIPT_DIR/$src" "$TMP_F"
  chmod 755 "$TMP_F"
  mv -f "$TMP_F" "$ROOT/$f"
done

shell_quote() {
  "$PY_BIN" -B -c 'import shlex, sys; print(shlex.quote(sys.argv[1]))' "$1"
}

WRAPPER_TMP="$BIN_DIR/.gemini-task-bridge.tmp.$$"
cat > "$WRAPPER_TMP" <<EOF
#!/bin/sh
# Baked defaults sit behind either prefix; the bridge handles precedence.
if [ "\${T3_GEMINI_BRIDGE_ROOT+x}" != x ]; then export T3_GEMINI_BRIDGE_ROOT=$(shell_quote "$ROOT"); fi
if [ "\${T3_GEMINI_BRIDGE_LABEL+x}" != x ]; then export T3_GEMINI_BRIDGE_LABEL=$(shell_quote "$LABEL"); fi
exec $(shell_quote "$PY_BIN") -B $(shell_quote "$ROOT/gemini_task_bridge.py") "\$@"
EOF
chmod 755 "$WRAPPER_TMP"
cp -p "$WRAPPER_TMP" "$BIN_DIR/.t3-gemini-bridge.tmp.$$"
mv -f "$BIN_DIR/.t3-gemini-bridge.tmp.$$" "$BIN_DIR/t3-gemini-bridge"
mv -f "$WRAPPER_TMP" "$BIN_DIR/gemini-task-bridge"

# Initialize directories/config/ledger safely without touching existing state files
STATUS_JSON="$(GEMINI_TASK_BRIDGE_ROOT="$ROOT" GEMINI_TASK_BRIDGE_LABEL="$LABEL" \
  "$BIN_DIR/gemini-task-bridge" status --json)"

RESOLVED_TCC_PY="$(bridge_python 'print(tb.resolve_launchagent_python())')"

echo "Installed gemini-task-bridge:"
echo "  Bridge root : $ROOT"
echo "  CLI wrapper : $BIN_DIR/gemini-task-bridge"
echo "  LaunchAgent : $LABEL"
echo "  TCC Python  : $RESOLVED_TCC_PY"

if [[ "$(uname -s)" == "Darwin" ]]; then
  if [[ ! -d "/Applications/Gemini.app" && ! -d "$HOME/Applications/Gemini.app" ]]; then
    echo "  [warn] Gemini.app not found in /Applications or ~/Applications"
  fi
fi

T3_CLI="$(bridge_python 'print(tb.resolve_default_t3_cli())')"
if [[ -x "$T3_CLI" ]]; then
  echo "  T3 CLI      : $T3_CLI"
else
  echo "  [info] t3 CLI not found (optional; only required for adapter=t3 pairs; adapter=local and MCP work without it)"
fi

if "$PY_BIN" -c '
import json, sys
s = json.loads(sys.stdin.read())
agent = s.get("agent") or {}
dh = s.get("daemonHealth") or {}
caps = dh.get("capabilities") or []
sys.exit(0 if (agent.get("loaded") and "local_adapter" not in caps) else 1)
' <<< "$STATUS_JSON" 2>/dev/null; then
  echo ""
  echo "  [notice] An older LaunchAgent daemon is currently running on $ROOT without v2.1 capabilities."
  echo "           Follow the controlled cutover steps (mode t3-all -> drain -> bootout -> bootstrap) before adding local pairs."
fi

if [[ "$ADD_TO_PATH" == "true" ]]; then
  case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *)
      ZSHRC="$HOME/.zshrc"
      PATH_LINE='export PATH="$HOME/.local/bin:$PATH"'
      if [[ ! -f "$ZSHRC" ]] || ! grep -Fqx -e "$PATH_LINE" "$ZSHRC"; then
        if [[ -f "$ZSHRC" ]]; then
          cp -p "$ZSHRC" "$ZSHRC.gemini-task-bridge.bak"
        fi
        # Separate the new export even if the existing file has no final newline.
        [[ ! -s "$ZSHRC" ]] || printf '\n' >> "$ZSHRC"
        printf '%s\n' "$PATH_LINE" >> "$ZSHRC"
      fi
      ;;
  esac
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    echo ""
    if [[ "$ADD_TO_PATH" == "true" && "$BIN_DIR" == "$HOME/.local/bin" ]]; then
      echo "Hint: Start a new zsh shell to load PATH from ~/.zshrc."
    else
      echo "Hint: $BIN_DIR is not in your PATH. Add it in your shell profile:"
      echo "  export PATH=\"$BIN_DIR:\$PATH\""
    fi
    ;;
esac

if [[ "$INSTALL_SERVICE" == "true" ]]; then
  echo ""
  echo "Installing LaunchAgent service..."
  GEMINI_TASK_BRIDGE_ROOT="$ROOT" GEMINI_TASK_BRIDGE_LABEL="$LABEL" "$BIN_DIR/gemini-task-bridge" service install
  if [[ "$OPEN_ACCESSIBILITY" == "true" && "$(uname -s)" == "Darwin" ]]; then
    sleep 3
    if GEMINI_TASK_BRIDGE_ROOT="$ROOT" GEMINI_TASK_BRIDGE_LABEL="$LABEL" \
      "$BIN_DIR/gemini-task-bridge" doctor --json | "$PY_BIN" -c '
import json, sys
sys.exit(json.load(sys.stdin).get("stage") != "daemon_accessibility")
'; then
      open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility" || true
      case "$RESOLVED_TCC_PY" in
        */Python.app/Contents/MacOS/Python)
          if open -R "${RESOLVED_TCC_PY%/Contents/MacOS/Python}"; then
            echo "请把选中的 Python 打开辅助功能开关。"
          fi
          ;;
      esac
    fi
  fi
fi

echo ""
echo "Next steps:"
echo "  1. In macOS System Settings -> Privacy & Security -> Accessibility (and Full Disk Access if workspaces live in Desktop/Documents), enable:"
echo "       $RESOLVED_TCC_PY"
if [[ "$INSTALL_SERVICE" != "true" ]]; then
  echo "  2. Install and start the LaunchAgent daemon:"
  echo "       $BIN_DIR/gemini-task-bridge service install"
  echo "  3. Verify health:"
  echo "       $BIN_DIR/gemini-task-bridge doctor --json"
else
  echo "  2. Verify health:"
  echo "       $BIN_DIR/gemini-task-bridge doctor --json"
fi

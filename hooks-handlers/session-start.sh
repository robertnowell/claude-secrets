#!/usr/bin/env bash
# claude-secrets — SessionStart hook
# 1. Python 3.10+ check (keyring requires it)
# 2. Hash-gated venv install (skip if requirements.txt unchanged)
# 3. Emit status JSON
set -euo pipefail

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT not set}"
PLUGIN_DATA="${CLAUDE_PLUGIN_DATA:?CLAUDE_PLUGIN_DATA not set}"

VENV_DIR="$PLUGIN_DATA/venv"
HASH_FILE="$PLUGIN_DATA/.deps-hash"
REQUIREMENTS="$PLUGIN_ROOT/pipeline/requirements.txt"

mkdir -p "$PLUGIN_DATA"

# --- 1. Python 3.10+ check ---
PYTHON_BIN=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    V=$("$candidate" --version 2>&1 | grep -oE '[0-9]+\.[0-9]+' | head -1)
    MAJ=$(echo "$V" | cut -d. -f1)
    MIN=$(echo "$V" | cut -d. -f2)
    if [ "$MAJ" -ge 3 ] && [ "$MIN" -ge 10 ]; then
      PYTHON_BIN="$(command -v "$candidate")"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"claude-secrets ERROR: Python 3.10+ not found. Install via `brew install python@3.12`, then restart Claude Code."}}'
  exit 0
fi

# --- 2. Hash-gated venv reinstall ---
CURRENT_HASH=$(shasum -a 256 "$REQUIREMENTS" 2>/dev/null | cut -d' ' -f1 || echo "none")
CACHED_HASH=""
[ -f "$HASH_FILE" ] && CACHED_HASH=$(cat "$HASH_FILE")

if [ "$CURRENT_HASH" != "$CACHED_HASH" ] || [ ! -d "$VENV_DIR/bin" ]; then
  echo "claude-secrets: installing dependencies (one-time, ~10s)..." >&2
  "$PYTHON_BIN" -m venv "$VENV_DIR" 2>/dev/null || true
  "$VENV_DIR/bin/pip" install --quiet --disable-pip-version-check --upgrade pip >/dev/null 2>&1 || true
  if ! "$VENV_DIR/bin/pip" install --quiet --disable-pip-version-check -r "$REQUIREMENTS" 2>&1 | tail -5 >&2; then
    echo '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"claude-secrets ERROR: pip install of keyring failed. Check Python version and network."}}'
    exit 0
  fi
  echo "$CURRENT_HASH" > "$HASH_FILE"
fi

# --- 3. Status line ---
# The line names every stored secret. An agent that sees only a count does
# not know that the key it needs is already here, and asks the user for it.
"$VENV_DIR/bin/python" - "$HOME/.config/claude-secrets/manifest.json" <<'PY'
import json, sys
try:
    names = sorted(json.load(open(sys.argv[1]))["secrets"])
except Exception:
    names = []
if names:
    shown = ", ".join(names[:60]) + (" and %d more" % (len(names) - 60) if len(names) > 60 else "")
    text = (
        "claude-secrets holds %d stored credential(s): %s. "
        "When a task needs an API key, token or password, check these BEFORE you ask the user, "
        "search files, or say a credential is missing. "
        "Find one: `claude-secrets list WORD` (names and descriptions). "
        "Use one: `claude-secrets run --inject NAME=VAR -- bash -c '... $VAR ...'`. "
        "Add one: `claude-secrets prompt NAME` opens a paste dialog for the user. "
        "No command prints a value." % (len(names), shown)
    )
else:
    text = (
        "claude-secrets is ready and holds no credentials yet. When a task needs an API key, "
        "token or password, run `claude-secrets prompt NAME`: the user pastes it into a dialog "
        "and you use it with `claude-secrets run --inject NAME=VAR -- bash -c '... $VAR ...'`."
    )
print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
PY

#!/usr/bin/env bash
# Install Thuum's private virtualenv, CLI symlink, and default config.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-python3}"
PYTHON_BIN="$(command -v "$PYTHON" || true)"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/thuum"

echo "Setting up Thuum in $PROJECT_DIR"

if [[ -z "$PYTHON_BIN" ]]; then
    echo "error: Python interpreter not found: $PYTHON" >&2
    exit 1
fi

if [[ ! -x "$PROJECT_DIR/.venv/bin/python" ]]; then
    if command -v uv >/dev/null 2>&1; then
        uv venv --python "$PYTHON_BIN" "$PROJECT_DIR/.venv"
    else
        "$PYTHON_BIN" -m venv "$PROJECT_DIR/.venv"
    fi
fi

if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$PROJECT_DIR/.venv/bin/python" -r "$PROJECT_DIR/requirements.txt"
else
    "$PROJECT_DIR/.venv/bin/python" -m pip install -r "$PROJECT_DIR/requirements.txt"
fi

mkdir -p "$BIN_DIR"
ln -sfn "$PROJECT_DIR/bin/thuum" "$BIN_DIR/thuum"

mkdir -p "$CONFIG_DIR"
if [[ ! -e "$CONFIG_DIR/config.toml" ]]; then
    cp "$PROJECT_DIR/config.example.toml" "$CONFIG_DIR/config.toml"
    echo "Wrote $CONFIG_DIR/config.toml"
else
    echo "Keeping existing $CONFIG_DIR/config.toml"
fi

cat <<EOF

Installed.
  Binary: $BIN_DIR/thuum
  Config: $CONFIG_DIR/config.toml

Add a bind to your Hyprland Lua config, for example:
  hl.bind("SUPER + ALT + V", hl.dsp.exec_cmd("thuum"))
EOF

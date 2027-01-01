#!/usr/bin/env bash
# Standalone launcher for the Blood Azure Service Bus emulator.
# Usage: ./run.sh [PORT]   (default: 5672, or $SERVICEBUS_PORT)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

BIN="$ROOT/build/azure-servicebus"
BLOOD="${BLOOD:-}"
if [[ -z "$BLOOD" ]]; then
  if command -v blood >/dev/null 2>&1; then
    BLOOD="$(command -v blood)"
  elif [[ -x "$HOME/.local/bin/blood" ]]; then
    BLOOD="$HOME/.local/bin/blood"
  elif [[ -x "$HOME/.blood/bin/blood" ]]; then
    BLOOD="$HOME/.blood/bin/blood"
  else
    echo "servicebus: blood compiler not found in PATH (set BLOOD=/path/to/blood)" >&2
    exit 1
  fi
fi

needs_build=0
if [[ ! -x "$BIN" ]]; then
  needs_build=1
elif [[ -n "$(find "$ROOT" -maxdepth 1 -name '*.blood' -newer "$BIN" -print -quit)" ]]; then
  needs_build=1
fi
if [[ "$needs_build" == "1" ]]; then
  mkdir -p "$ROOT/build"
  "$BLOOD" build servicebus.main --frozen -o "$BIN" >/dev/null
fi

exec "$BIN" "$@"

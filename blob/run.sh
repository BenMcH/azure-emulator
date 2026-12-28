#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if [ $# -ge 1 ] && [ "${1#-}" = "$1" ]; then
    export BLOB_PORT="$1"
    shift
fi

BLOOD="${BLOOD:-}"
if [ -z "$BLOOD" ]; then
    BLOOD="$(command -v blood || true)"
fi
if [ -z "$BLOOD" ] && [ -x "$HOME/.blood/bin/blood" ]; then
    BLOOD="$HOME/.blood/bin/blood"
fi
if [ -z "$BLOOD" ] || [ ! -x "$BLOOD" ]; then
    echo "blob: Blood compiler not found (set BLOOD or install blood on PATH)" >&2
    exit 1
fi

mkdir -p build
BIN="$DIR/build/blob-server"
NEED_BUILD=0
if [ ! -x "$BIN" ]; then
    NEED_BUILD=1
elif [ -n "$(find "$DIR" "$DIR/../httpwire" -maxdepth 1 -name '*.blood' -newer "$BIN" -print -quit)" ]; then
    NEED_BUILD=1
fi
if [ "$NEED_BUILD" = "1" ]; then
    "$BLOOD" build blob.main -o "$BIN" >&2
fi

exec "$BIN" "$@"

#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --host)
            export COSMOS_HOST="$2"
            shift 2
            ;;
        --port)
            export COSMOS_PORT="$2"
            shift 2
            ;;
        --host=*)
            export COSMOS_HOST="${1#*=}"
            shift
            ;;
        --port=*)
            export COSMOS_PORT="${1#*=}"
            shift
            ;;
        --help|-h|--version)
            shift
            ;;
        *)
            if [[ "$1" =~ ^[0-9]+$ ]]; then
                export COSMOS_PORT="$1"
                shift
            else
                echo "cosmos: unknown argument: $1" >&2
                exit 2
            fi
            ;;
    esac
done

BLOOD="${BLOOD:-}"
if [ -z "$BLOOD" ]; then
    BLOOD="$(command -v blood || true)"
fi
if [ -z "$BLOOD" ] && [ -x "$HOME/.blood/bin/blood" ]; then
    BLOOD="$HOME/.blood/bin/blood"
fi
if [ -z "$BLOOD" ] || [ ! -x "$BLOOD" ]; then
    echo "cosmos: Blood compiler not found (set BLOOD or install blood on PATH)" >&2
    exit 1
fi

mkdir -p build
BIN="$DIR/build/cosmos-server"
NEED_BUILD=0
if [ ! -x "$BIN" ]; then
    NEED_BUILD=1
elif [ -n "$(find "$DIR" "$DIR/../httpwire" -maxdepth 1 -name '*.blood' -newer "$BIN" -print -quit)" ]; then
    NEED_BUILD=1
fi
if [ "$NEED_BUILD" = "1" ]; then
    "$BLOOD" build cosmos.main -o "$BIN" >&2
fi

exec "$BIN"

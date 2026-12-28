#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

HELP=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --host)
            export TABLES_HOST="$2"
            shift 2
            ;;
        --port)
            export TABLES_PORT="$2"
            shift 2
            ;;
        --host=*)
            export TABLES_HOST="${1#*=}"
            shift
            ;;
        --port=*)
            export TABLES_PORT="${1#*=}"
            shift
            ;;
        --help|-h|--version)
            HELP="$1"
            shift
            ;;
        *)
            if [[ "$1" =~ ^[0-9]+$ ]]; then
                export TABLES_PORT="$1"
                shift
            else
                echo "tables: unknown argument: $1" >&2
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
    echo "tables: Blood compiler not found (set BLOOD or install blood on PATH)" >&2
    exit 1
fi

mkdir -p build
BIN="$DIR/build/tables-server"
NEED_BUILD=0
if [ ! -x "$BIN" ]; then
    NEED_BUILD=1
elif [ -n "$(find "$DIR" "$DIR/../httpwire" -maxdepth 1 -name '*.blood' -newer "$BIN" -print -quit)" ]; then
    NEED_BUILD=1
fi
if [ "$NEED_BUILD" = "1" ]; then
    "$BLOOD" build tables.main -o "$BIN" >&2
fi

if [ -n "$HELP" ]; then
    exec "$BIN" "$HELP"
fi
exec "$BIN"

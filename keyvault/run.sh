#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST="${KEYVAULT_HOST:-127.0.0.1}"
HTTPS_PORT="${KEYVAULT_PORT:-8443}"
# KEYVAULT_BACKEND_PORT is accepted for backwards compatibility; direct TLS
# in the Blood binary no longer needs an internal plaintext backend port.

mkdir -p "$DIR/.build" "$DIR/.runtime"
BIN="$DIR/.build/keyvault"

if [[ ! -x "$BIN" ]] || [[ -n "$(find "$DIR" -maxdepth 1 \( -name '*.blood' -o -name 'tls_shim.c' \) -newer "$BIN" -print -quit 2>/dev/null)" ]]; then
    (cd "$DIR" && blood build keyvault.main --release --opt=z -o "$BIN" >/dev/null)
fi

CERT="$DIR/.runtime/cert.pem"
KEY="$DIR/.runtime/key.pem"
if [[ ! -s "$CERT" || ! -s "$KEY" ]]; then
    openssl req -x509 -newkey rsa:2048 -nodes \
        -keyout "$KEY" -out "$CERT" -days 3650 \
        -subj "/CN=127.0.0.1" \
        -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" \
        -addext "basicConstraints=critical,CA:TRUE" >/dev/null 2>&1
fi

# Some compact/relocated Linux toolchains use a loader that does not read the
# host's /etc/ld.so.cache; append /usr/lib so system libssl/libcrypto resolve.
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:+${LD_LIBRARY_PATH}:}/usr/lib"

exec "$BIN" \
    --host "$HOST" \
    --port "$HTTPS_PORT" \
    --cert "$CERT" \
    --key "$KEY"

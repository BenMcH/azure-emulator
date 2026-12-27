#!/usr/bin/env bash
set -eu
mkdir -p "$1"
if [[ ! -s "$1/cert.pem" || ! -s "$1/key.pem" ]]; then
    openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
        -keyout "$1/key.pem" -out "$1/cert.pem" -subj "/CN=localhost" \
        -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" \
        -addext "basicConstraints=critical,CA:TRUE" 2>/dev/null
fi

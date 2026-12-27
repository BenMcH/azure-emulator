#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
ports=(5672 8081 8443 10000 10001 10002 10003 18082)
args=()
for port in "${ports[@]}"; do args+=(-p "127.0.0.1::$port"); done
id=$(docker run -d -e SERVICEBUS_LOCK_MS=1200 -e SERVICEBUS_SESSION_LOCK_MS=1200 "${args[@]}" "${IMAGE:-azure-emulator:local}")
cert=$(mktemp)
trap 'docker rm -f "$id" >/dev/null; rm -f "$cert"' EXIT
docker cp "$id:/app/keyvault/.runtime/cert.pem" "$cert"
export TEST_KEYVAULT_CERT="$cert"
docker top "$id"
mapped() { docker port "$id" "$1" | cut -d: -f2; }
export TEST_SHORT_LOCK_PORT=$(mapped 5672)
COSMOS_PORT=$(mapped 8081) KEYVAULT_PORT=$(mapped 8443) SERVICEBUS_PORT=$(mapped 5672) BLOB_PORT=$(mapped 10000) QUEUES_PORT=$(mapped 10001) TABLES_PORT=$(mapped 10002) \
FILES_PORT=$(mapped 10003) APPCONFIG_PORT=$(mapped 18082) make test-monolith

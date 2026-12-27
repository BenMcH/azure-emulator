#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export AZURE_EMULATOR_IMAGE="${IMAGE:-azure-emulator:local}"
export COMPOSE_PROJECT_NAME="config-check-$$"
export COSMOS_PORT=0
export SERVICEBUS_PORT=0
export KEYVAULT_PORT=0 BLOB_PORT=0 QUEUES_PORT=0 TABLES_PORT=0 FILES_PORT=0 APPCONFIG_PORT=0
tmp=$(mktemp -d)
trap 'docker compose down >/dev/null; rm -rf "$tmp"' EXIT
export EMULATOR_CONFIG_FILE="$tmp/emulator.conf"
cat >"$EMULATOR_CONFIG_FILE" <<'CONF'
# Only two services. The invalid TLS path must never be opened.
SERVICES=cosmos,servicebus
KEYVAULT_CERT=/missing
SERVICEBUS_LOCK_MS=1200
CONF
docker compose up -d
port=$(docker compose port emulator 8081 | cut -d: -f2)
curl --retry 4 --retry-connrefused -fsS "http://127.0.0.1:$port/" >/dev/null
port=$(docker compose port emulator 10000 | cut -d: -f2)
if curl -s --max-time 2 "http://127.0.0.1:$port/"; then
    echo 'Unexpected Blob listener' >&2
    exit 1
fi
export TEST_SHORT_LOCK_PORT=$(docker compose port emulator 5672 | cut -d: -f2)
.venv/bin/python -m pytest -q servicebus/tests -k peek_lock_expiry
run_config() {
    timeout 5 docker run --rm -v "$EMULATOR_CONFIG_FILE:/config:ro" -e AZURE_EMULATOR_CONFIG=/config "$@" "$AZURE_EMULATOR_IMAGE"
}
for setting in 'SERVICES=typo' 'INVALID=1' 'COSMOS_PORT=65536' 'SERVICEBUS_LOCK_MS=-1' 'BLOB_PORT=1
BLOB_PORT=2'; do
    echo "$setting" > "$EMULATOR_CONFIG_FILE"
    if run_config >"$tmp/error" 2>&1; then exit 1; fi
    grep -q 'azure-emulator:' "$tmp/error" || { cat "$tmp/error"; exit 1; }
done
echo 'SERVICES=cosmos' > "$EMULATOR_CONFIG_FILE"
if run_config -e COSMOS_PORT=invalid >"$tmp/error" 2>&1; then exit 1; fi
grep -q COSMOS_PORT "$tmp/error"

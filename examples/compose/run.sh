#!/usr/bin/env bash
# Start the Compose project, run the Python integration tests against it, and
# tear everything down. Requires azure-emulator:local or AZURE_EMULATOR_IMAGE.
set -euo pipefail
cd "$(dirname "$0")"

export AZURE_EMULATOR_IMAGE="${AZURE_EMULATOR_IMAGE:-${IMAGE:-azure-emulator:local}}"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-azure-emulator-compose-example-$$}"

if ! docker image inspect "$AZURE_EMULATOR_IMAGE" >/dev/null 2>&1; then
    echo "error: $AZURE_EMULATOR_IMAGE is not available. Build it with ./packaging/image.sh or set AZURE_EMULATOR_IMAGE (or IMAGE)." >&2
    exit 1
fi

python="${PYTHON:-}"
if [[ -z "$python" ]]; then
    for candidate in ../../.venv/bin/python python3; do
        if command -v "$candidate" >/dev/null 2>&1; then
            python="$candidate"
            break
        fi
    done
fi
if [[ -z "$python" ]]; then
    echo "error: python3 not found; set PYTHON" >&2
    exit 1
fi

tmpdir="$(mktemp -d)"
cleanup() {
    local status=$?
    docker compose down --remove-orphans >/dev/null 2>&1 || true
    rm -rf "$tmpdir"
    exit "$status"
}
trap cleanup EXIT

docker compose up -d

mapped_port() {
    docker compose port emulator "$1" | head -n 1 | awk -F: '{print $NF}'
}

wait_port() {
    local port=$1
    for _ in $(seq 1 150); do
        if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
            exec 3>&- 3<&-
            return 0
        fi
        sleep 0.1
    done
    echo "error: emulator port $port did not become ready" >&2
    docker compose logs emulator >&2 || true
    return 1
}

export EMULATOR_SERVICEBUS_PORT="$(mapped_port 5672)"
export EMULATOR_KEYVAULT_PORT="$(mapped_port 8443)"
export EMULATOR_BLOB_PORT="$(mapped_port 10000)"
export EMULATOR_COSMOS_PORT="$(mapped_port 8081)"
for key in SERVICEBUS KEYVAULT BLOB COSMOS; do
    var="EMULATOR_${key}_PORT"
    wait_port "${!var}"
done

export EMULATOR_BLOB_ENDPOINT="http://127.0.0.1:${EMULATOR_BLOB_PORT}/devstoreaccount1"
export EMULATOR_KEYVAULT_URL="https://127.0.0.1:${EMULATOR_KEYVAULT_PORT}"
export EMULATOR_COSMOS_ENDPOINT="http://127.0.0.1:${EMULATOR_COSMOS_PORT}"
export EMULATOR_KEYVAULT_CA_CERT="$tmpdir/cert.pem"
docker compose cp emulator:/app/keyvault/.runtime/cert.pem "$EMULATOR_KEYVAULT_CA_CERT" >/dev/null

"$python" -m pytest -q test_services.py "$@"

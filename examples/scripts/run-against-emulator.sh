#!/usr/bin/env bash
# Start the local azure-emulator:local image on ephemeral loopback ports, run
# one or all examples with matching endpoints and its local TLS certificate,
# then stop the container and remove temporary files.
#
# Usage: examples/scripts/run-against-emulator.sh [python|node|dotnet|all]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMAGE="${IMAGE:-azure-emulator:local}"
TARGET="${1:-all}"

case "$TARGET" in
    python|node|dotnet|all) ;;
    *)
        echo "usage: $0 [python|node|dotnet|all]" >&2
        exit 2
        ;;
esac

for command in docker awk; do
    if ! command -v "$command" >/dev/null 2>&1; then
        echo "error: required command not found: $command" >&2
        exit 1
    fi
done

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    echo "error: Docker image $IMAGE is not available locally." >&2
    echo "Build it from the repository root with ./packaging/image.sh or set IMAGE." >&2
    exit 1
fi

container_id=""
tmpdir=""
cleanup() {
    local status=$?
    if [[ -n "$container_id" ]]; then
        docker rm -f "$container_id" >/dev/null 2>&1 || true
    fi
    if [[ -n "$tmpdir" && -d "$tmpdir" ]]; then
        rm -rf "$tmpdir"
    fi
    exit "$status"
}
trap cleanup EXIT

tmpdir="$(mktemp -d)"
container_name="azure-emulator-examples-$$"
container_args=()
for port in 5672 8081 8443 10000 10001 10002 10003 18082; do
    container_args+=(-p "127.0.0.1::$port")
done

echo "[examples] starting $IMAGE as $container_name on loopback ports"
container_id="$(docker run -d --rm --name "$container_name" \
    "${container_args[@]}" "$IMAGE")"

mapped_port() {
    docker port "$container_id" "$1" | head -n 1 | awk -F: '{print $NF}'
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
    docker logs "$container_id" >&2 || true
    return 1
}

sb_port="$(mapped_port 5672)"
cosmos_port="$(mapped_port 8081)"
keyvault_port="$(mapped_port 8443)"
blob_port="$(mapped_port 10000)"
queue_port="$(mapped_port 10001)"
table_port="$(mapped_port 10002)"
for port in "$sb_port" "$cosmos_port" "$keyvault_port" "$blob_port" "$queue_port" "$table_port"; do
    wait_port "$port"
done

cert_path="$tmpdir/keyvault-cert.pem"
docker cp "$container_id:/app/keyvault/.runtime/cert.pem" "$cert_path" >/dev/null

export BLOB_ENDPOINT="http://127.0.0.1:${blob_port}/devstoreaccount1"
export QUEUE_ENDPOINT="http://127.0.0.1:${queue_port}/devstoreaccount1"
export TABLE_ENDPOINT="http://127.0.0.1:${table_port}/devstoreaccount1"
export COSMOS_ENDPOINT="http://127.0.0.1:${cosmos_port}"
export KEYVAULT_URL="https://127.0.0.1:${keyvault_port}"
export SERVICEBUS_CONNECTION_STRING="Endpoint=sb://localhost:${sb_port};SharedAccessKeyName=RootManageSharedAccessKey;SharedAccessKey=SAS_KEY_VALUE;UseDevelopmentEmulator=true;"
export KEYVAULT_CA_CERT="$cert_path"
export NODE_EXTRA_CA_CERTS="$cert_path"

run_python() {
    local python_bin="${PYTHON:-}"
    if [[ -z "$python_bin" ]]; then
        if [[ -x "$REPO_ROOT/examples/python/.venv/bin/python" ]]; then
            python_bin="$REPO_ROOT/examples/python/.venv/bin/python"
        elif [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
            python_bin="$REPO_ROOT/.venv/bin/python"
        else
            python_bin="python3"
        fi
    fi
    echo "[examples] python: $python_bin examples/python/main.py"
    "$python_bin" "$REPO_ROOT/examples/python/main.py"
}

run_node() {
    if ! command -v npm >/dev/null 2>&1; then
        echo "error: npm is required for the Node example" >&2
        exit 1
    fi
    if [[ ! -d "$REPO_ROOT/examples/node/node_modules" ]]; then
        echo "error: Node dependencies are missing. Run: npm ci --prefix examples/node" >&2
        exit 1
    fi
    npm --prefix "$REPO_ROOT/examples/node" run --silent build
    echo "[examples] node: node examples/node/dist/main.js"
    node "$REPO_ROOT/examples/node/dist/main.js"
}

run_dotnet() {
    local dotnet_bin="${DOTNET:-dotnet}"
    if ! command -v "$dotnet_bin" >/dev/null 2>&1; then
        echo "error: .NET 8 SDK is required (set DOTNET=/path/to/dotnet)" >&2
        exit 1
    fi
    local project="$REPO_ROOT/examples/dotnet/OrderFlow/OrderFlow.csproj"
    echo "[examples] dotnet: build and run examples/dotnet/OrderFlow"
    "$dotnet_bin" build "$project" --nologo -v quiet
    "$dotnet_bin" run --project "$project" --no-build
}

case "$TARGET" in
    python) run_python ;;
    node) run_node ;;
    dotnet) run_dotnet ;;
    all)
        run_python
        run_node
        run_dotnet
        ;;
esac

echo "[examples] $TARGET completed successfully; cleaning up emulator"

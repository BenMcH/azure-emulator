<img src="assets/cloud-falcon.png" width="192" alt="Azure Emulator cloud falcon">

# Azure Emulator

[![Integration tests](https://github.com/BenMcH/azure-emulator/actions/workflows/ci.yml/badge.svg)](https://github.com/BenMcH/azure-emulator/actions/workflows/ci.yml)

Run Azure SDK integration tests locally with one in-memory process. Nine data
plane services share eight ports and one event loop written in Blood. Restart
the container to clear all data. No Azure subscription is required.

## Quick start

Start all endpoints on loopback with the public Linux x86-64 image. An offline archive is also available from [release 0.2](https://github.com/BenMcH/azure-emulator/releases/tag/0.2).

```sh
docker pull ghcr.io/benmch/azure-emulator:0.2
docker run --rm -p 127.0.0.1:5672:5672 -p 127.0.0.1:8081:8081 -p 127.0.0.1:8443:8443 \
  -p 127.0.0.1:10000-10003:10000-10003 -p 127.0.0.1:18082:18082 ghcr.io/benmch/azure-emulator:0.2
```

Try the [Cosmos Python example](#cosmos-db-for-nosql) below or open a service
guide for SDK configuration and compatibility limits.

**For isolated tests only.** Use fake credentials. Authentication is simulated,
the image contains a disposable TLS key, and some Azure behaviors are incomplete.
Service Bus uses plain AMQP. Key Vault currently supports secrets. This is an
independent project with no Microsoft affiliation.

## Configure a test project with Docker Compose

Commit [emulator.conf](emulator.conf) next to [compose.yaml](compose.yaml).
Compose mounts the file read-only. The Blood process reads it once at startup.
Release 0.2 and later include configuration file support.

```sh
docker compose up -d
# Run your tests here
docker compose down
```

Build the local image first with `./packaging/image.sh` when working from a
checkout.

For a project that uses just Service Bus, Blob Storage and Cosmos, the entire
configuration can be as small as this. Blob includes Data Lake Gen2.

```ini
SERVICES=servicebus,blob,cosmos
SERVICEBUS_LOCK_MS=1500
SERVICEBUS_SESSION_LOCK_MS=3000
```

For an existing Compose project, add a service like this and publish only the
ports needed by tests running on the host.

```yaml
services:
  emulator:
    image: azure-emulator:local
    environment:
      AZURE_EMULATOR_CONFIG: /config/emulator.conf
    volumes:
      - ./emulator.conf:/config/emulator.conf:ro
    ports:
      - "127.0.0.1:5672:5672"
      - "127.0.0.1:10000:10000"
      - "127.0.0.1:28081:8081"
```

The last mapping exposes Cosmos on port 28081 on the host. Other containers use
`http://emulator:8081`. If you change an internal listener port in the file,
update the corresponding Compose target. Removing a listener does not remove a
published port mapping from Compose.

- Use unquoted `KEY=value` lines and full-line `#` comments. Unknown or duplicate
  keys and invalid service names stop startup.
- Container environment variables override the file, then built-in defaults
  apply. Omitting `SERVICES` enables every listener. The endpoint table lists
  the host and port keys. Certificate paths are relative to the process working
  directory unless absolute. Mount custom certificates separately.
- Recreate the container after edits with `docker compose up -d --force-recreate`.
  This clears in-memory state. To use a different file with the supplied Compose
  project, run `EMULATOR_CONFIG_FILE=./ci.conf docker compose up -d`.
- Outside Docker, run `AZURE_EMULATOR_CONFIG=./emulator.conf ./azure-emulator`.

For a runnable project with its own config, Compose file and Python SDK tests,
see [examples/compose](examples/compose/README.md). Run it with
`examples/compose/run.sh` after building the local image.

## Native SDK examples

Follow an order from a signed blob through a storage queue to updated Table
and Cosmos DB records. The worker verifies the signature using a Key Vault
secret. The Python example also publishes and settles a Service Bus event.

- [Python](examples/python/main.py)
- [TypeScript / Node.js](examples/node/src/main.ts)
- [C# / .NET](examples/dotnet/OrderFlow/Program.cs)

After [installing example dependencies](examples/README.md#prerequisites), run
one language or all three. The runner starts a disposable container on temporary
ports and cleans up afterwards.

```sh
IMAGE=ghcr.io/benmch/azure-emulator:0.2 examples/scripts/run-against-emulator.sh all
```

See the [compatibility matrix](examples/README.md#compatibility-matrix) for
Service Bus and Cosmos SDK limitations.

## Endpoints

| Endpoint | Default URL | Overrides |
| --- | --- | --- |
| [Service Bus (AMQP)](servicebus/README.md) | `sb://localhost:5672` | `SERVICEBUS_HOST`, `SERVICEBUS_PORT` |
| [Cosmos DB for NoSQL](cosmos/README.md) | `http://127.0.0.1:8081` | `COSMOS_HOST`, `COSMOS_PORT` |
| [Key Vault Secrets](keyvault/README.md) | `https://127.0.0.1:8443` | `KEYVAULT_HOST`, `KEYVAULT_PORT` |
| [Blob and Data Lake](blob/README.md) | `http://127.0.0.1:10000/<account>` | `BLOB_HOST`, `BLOB_PORT` |
| [Queue Storage](queues/README.md) | `http://127.0.0.1:10001/<account>` | `QUEUES_HOST`, `QUEUES_PORT` |
| [Table Storage](tables/README.md) | `http://127.0.0.1:10002/<account>` | `TABLES_HOST`, `TABLES_PORT` |
| [Azure Files](files/README.md) | `http://127.0.0.1:10003/<account>` | `FILES_HOST`, `FILES_PORT` |
| [App Configuration](appconfig/README.md) | `http://127.0.0.1:18082` | `APPCONFIG_HOST`, `APPCONFIG_PORT` |

Service Bus message locks default to 30 seconds. Set `SERVICEBUS_LOCK_MS` to
change the duration in milliseconds. Session locks inherit that duration unless
you set `SERVICEBUS_SESSION_LOCK_MS` separately.

## Build from source

Run `./azure-emulator` with Blood 0.0.25, Clang and OpenSSL installed, or build the image locally.

Build on Linux with Blood, OpenSSL, binutils and Docker. The image uses the build host's
architecture and runtime libraries. All ports belong to the same executable.

```sh
./packaging/image.sh
docker run --rm \
  -p 127.0.0.1:5672:5672 -p 127.0.0.1:8081:8081 -p 127.0.0.1:8443:8443 \
  -p 127.0.0.1:10000-10003:10000-10003 -p 127.0.0.1:18082:18082 \
  azure-emulator:local
```

Each image build generates a disposable local certificate and private key shared by containers from that image. Use only for local tests. To supply a different pair, mount the files and set `KEYVAULT_CERT` and `KEYVAULT_KEY` to their container paths.

Run `make test-monolith` against a fresh local source build on the default ports.
Or run `./packaging/test.sh` to test the built image on temporary loopback ports.
The Docker test runner sets both lock durations to 1,200 ms so expiry and
redelivery tests run against the same process as the other SDK suites.

## Cosmos DB for NoSQL

Use the HTTP gateway with a disposable base64 key. The emulator accepts local
test credentials without validating signatures. See [Cosmos DB support](cosmos/README.md)
for the SQL subset, partition behavior and limitations.

```python
from azure.cosmos import CosmosClient, PartitionKey

with CosmosClient("http://127.0.0.1:8081", credential="bG9jYWw=") as client:
    db = client.create_database_if_not_exists(id="shop")
    orders = db.create_container_if_not_exists(id="orders", partition_key=PartitionKey(path="/tenant"))
    orders.upsert_item({"id": "42", "tenant": "north", "amount": 17})
    assert orders.read_item(item="42", partition_key="north")["amount"] == 17
```

## Development

### How requests reach a service

The [event loop](emulator/main.blood) polls all enabled listeners in one process.
[Listener setup](emulator/listeners.blood) registers each socket by descriptor.
For plain HTTP, [httpwire](httpwire/httpwire.blood) tracks the accepting listener
on each connection. It passes incoming bytes to the [service router](emulator/routes.blood)
and handles partial writes, rearming and cleanup. This also lets Blob Storage
send `100 Continue` before the final response.

Key Vault handles its own TLS handshake and Service Bus handles AMQP frames.
Both share the poller. The [cross-port tests](tests/test_monolith.py) exercise
interleaved requests, descriptor reuse and stalled clients.

### Running tests

Install Blood, GNU Make and uv. Run `make setup` to install the Python SDKs
and pytest in a local Python 3.12 environment.

| Service | Start | SDK suite |
| --- | --- | --- |
| Service Bus | `make run-servicebus` | `make test-servicebus` |
| Cosmos DB for NoSQL | `make run-cosmos` | `make test-cosmos` |
| Key Vault | `make run-keyvault` | `make test-keyvault` |
| App Configuration | `make run-appconfig` | `make test-appconfig` |
| [Blob and Data Lake](blob/README.md) | `make run-blob` | `make test-blob` |
| Queue Storage | `make run-queues` | `make test-queues` |
| Table Storage | `make run-tables` | `make test-tables` |
| Azure Files | `make run-files` | `make test-files` |

Run `make -k test` to exercise all suites and continue after failures.
Each suite runs in a separate Python process.

## Benchmarks

See the [runtime review](docs/review.md) for the populated database comparison,
tradeoffs and remaining optimization opportunities. Set `BENCH_ITEMS=500` to
read the last of 500 documents instead of the default single document.

After building the image, run `make setup && .venv/bin/python benchmarks/docker.py`.
Actions also records results in each run summary. One local Linux run measured a
15.36 MB image and a median **256 ms** from invoking Docker to a successful
Cosmos gateway response over five fresh starts. This includes port discovery
and excludes image pulls.

| SDK workers | Reads/s | Median | p95 |
| ---: | ---: | ---: | ---: |
| 1 | 649 | 1.51 ms | 1.65 ms |
| 8 | 374 | 19.84 ms | 38.66 ms |

Each row uses 32 warmups and 1,000 validated Cosmos point reads with a 1 KiB
payload through one Python SDK client. Results include client and Docker
network overhead. They measure this workload on one host, not server capacity.

## Releases

Pull requests and pushes to main build the image and run the Python SDK suites
against it. Numeric release tags also publish that tested image to GHCR and
attach a compressed Docker archive to GitHub Releases.

## License

[MIT](LICENSE)

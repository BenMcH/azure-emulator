# Official Azure SDK examples for the local emulator

Runnable integration examples that use the official native Azure SDKs for
Python, TypeScript/Node.js, and C#/.NET against the local
`azure-emulator:local` Docker image. Every client talks to the emulator over
loopback with disposable fake credentials. No request goes to Azure and no live
credential is required or accepted.

The examples implement the same order-fulfillment flow in each language:

1. Store a fake signing key in **Key Vault** and read it back.
2. Sign an order payload, upload it to **Blob Storage**, and enqueue a work
   item in **Queue Storage**.
3. Insert status tracking rows in **Table Storage** and upsert an order
   document in **Cosmos DB for NoSQL**.
4. Run an in-process worker that receives the queue item, downloads the blob,
   verifies the HMAC signature with the Key Vault secret, updates the Table and
   Cosmos records, and deletes the queue message.
5. Verify the final state through each native client and delete the resources
   it created.
6. In Python, also publish an `OrderProcessed` event through **Service Bus**,
   receive it with a peek-lock receiver, and settle it.

For a self-contained Docker Compose test project that uses its own
`emulator.conf`, see [compose/README.md](compose/README.md).

## Compatibility matrix

| Language | Key Vault | Blob | Queue | Table | Cosmos DB | Service Bus |
| --- | --- | --- | --- | --- | --- | --- |
| Python (`examples/python/main.py`) | Yes | Yes | Yes | Yes | Yes | Yes |
| TypeScript/Node (`examples/node`) | Yes | Yes | Yes | Yes | Yes | No (emulator AMQP limitation) |
| C#/.NET (`examples/dotnet/OrderFlow`) | Yes | Yes | Yes | Yes | Yes (point operations) | No (emulator SASL limitation) |

Service Bus is intentionally left out of the Node and .NET flows because the
current `azure-emulator:local` image cannot complete a connection with those
SDKs; see [Service Bus limitations](#service-bus-limitations). The Python
example exercises all six services end to end.

## Prerequisites

- Docker and the local image `azure-emulator:local` (build it from the
  repository root with `./packaging/image.sh` if it is not already present).
- Python 3.9+ (tested with 3.12) for the Python example.
- Node.js 20+ (tested with Node 26) and npm for the TypeScript example.
- .NET 8 SDK for the C# example.
- Network access the first time you install SDK packages; the examples
  themselves only connect to loopback.

Install the language dependencies once:

```sh
# Python
python3 -m venv examples/python/.venv
examples/python/.venv/bin/pip install -r examples/python/requirements.txt

# TypeScript/Node
npm ci --prefix examples/node
npm --prefix examples/node run build

# .NET (restores packages on first build)
dotnet build examples/dotnet/OrderFlow/OrderFlow.csproj --nologo
```

The .NET packages are pinned in `examples/dotnet/OrderFlow/OrderFlow.csproj`;
Python pins are in `examples/python/requirements.txt`; Node pins and the lock
file are in `examples/node/package.json` and `package-lock.json`.

## Run

The helper script starts a fresh `azure-emulator:local` container on ephemeral
loopback ports, copies its disposable Key Vault TLS certificate to a temporary
directory, exports matching endpoint variables, runs the requested example(s),
and removes the container and temporary files afterwards.

```sh
# Run all three languages sequentially
examples/scripts/run-against-emulator.sh all

# Or run one language
examples/scripts/run-against-emulator.sh python
examples/scripts/run-against-emulator.sh node
examples/scripts/run-against-emulator.sh dotnet
```

For Python the script uses `$PYTHON` if set, otherwise
`examples/python/.venv/bin/python`, the repository `.venv/bin/python`, or
`python3`. For .NET it uses `$DOTNET` if set, otherwise `dotnet`. You can
override the image with `IMAGE=...`.

### Manual run against a manually started container

If you prefer to manage the container yourself, start it with loopback port
publishing (the same defaults the README uses):

```sh
docker run -d --rm --name azure-emulator-examples \
  -p 127.0.0.1:5672:5672 -p 127.0.0.1:8081:8081 -p 127.0.0.1:8443:8443 \
  -p 127.0.0.1:10000-10003:10000-10003 -p 127.0.0.1:18082:18082 \
  azure-emulator:local

docker cp azure-emulator-examples:/app/keyvault/.runtime/cert.pem \
  /tmp/azure-emulator-cert.pem

export BLOB_ENDPOINT=http://127.0.0.1:10000/devstoreaccount1
export QUEUE_ENDPOINT=http://127.0.0.1:10001/devstoreaccount1
export TABLE_ENDPOINT=http://127.0.0.1:10002/devstoreaccount1
export COSMOS_ENDPOINT=http://127.0.0.1:8081
export KEYVAULT_URL=https://127.0.0.1:8443
export SERVICEBUS_CONNECTION_STRING="Endpoint=sb://localhost:5672;SharedAccessKeyName=RootManageSharedAccessKey;SharedAccessKey=SAS_KEY_VALUE;UseDevelopmentEmulator=true;"
export KEYVAULT_CA_CERT=/tmp/azure-emulator-cert.pem
export NODE_EXTRA_CA_CERTS=/tmp/azure-emulator-cert.pem

examples/python/.venv/bin/python examples/python/main.py
node examples/node/dist/main.js
dotnet run --project examples/dotnet/OrderFlow/OrderFlow.csproj
```

`KEYVAULT_CA_CERT` is used by the Python, Node, and .NET examples to trust the
emulator's self-signed local certificate. The Node example also works with
`NODE_EXTRA_CA_CERTS` alone. If `KEYVAULT_CA_CERT` is unset, Python and .NET
print a warning and disable local TLS verification for loopback; Node requires
one of the two trust settings or the Key Vault call fails with
`DEPTH_ZERO_SELF_SIGNED_CERT`.

### Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `BLOB_ENDPOINT` | `http://127.0.0.1:10000/devstoreaccount1` | Path-style Blob account endpoint |
| `QUEUE_ENDPOINT` | `http://127.0.0.1:10001/devstoreaccount1` | Path-style Queue account endpoint |
| `TABLE_ENDPOINT` | `http://127.0.0.1:10002/devstoreaccount1` | Path-style Table account endpoint |
| `COSMOS_ENDPOINT` | `http://127.0.0.1:8081` | Cosmos DB gateway endpoint |
| `KEYVAULT_URL` | `https://127.0.0.1:8443` | Key Vault HTTPS endpoint |
| `KEYVAULT_CA_CERT` | unset | Path to the local Key Vault certificate PEM |
| `SERVICEBUS_CONNECTION_STRING` | local emulator connection string | Python Service Bus connection string |
| `NODE_EXTRA_CA_CERTS` | unset | Node TLS trust PEM (alternative to `KEYVAULT_CA_CERT`) |

All credentials in the source files are fake local values: the standard
Azurite storage development key, the standard Cosmos DB emulator key, any
bearer token for Key Vault, and any Service Bus SAS key. The emulator accepts
requests without validating signatures.

## Cleanup

Each example deletes what it creates in a `finally` block: the Blob container,
the Queue, the Table, the Cosmos database, and the Key Vault secret (soft
delete followed by purge). Service Bus entities cannot be deleted through the
data-plane SDK and have no admin API in the emulator; the example uses a unique
queue name and the entity disappears when the emulator container stops.

The helper script always removes its container and temporary certificate via
an `EXIT` trap. For a manually started container:

```sh
docker rm -f azure-emulator-examples
rm -f /tmp/azure-emulator-cert.pem
```

You can also remove local build artifacts (`examples/node/node_modules`,
`examples/node/dist`, `examples/python/.venv`, and the .NET `bin`/`obj`
folders) with ordinary file removal; none are required to persist.

## Verified results

Against `azure-emulator:local` on loopback on 2026-12-27:

- `examples/scripts/run-against-emulator.sh all` completed with all three
  examples exiting 0.
- Python: Key Vault, Blob, Queue, Table, Cosmos DB (including parameterized SQL
  query), and Service Bus send/receive/complete all passed, including cleanup.
- Node/TypeScript: Key Vault, Blob, Queue, Table, and Cosmos DB (including
  parameterized SQL query) passed, including cleanup.
- .NET: Key Vault, Blob, Queue, Table, and Cosmos DB point upsert/read passed,
  including cleanup.

## Limitations

These are local test examples. The emulator is not a production Azure service
and its data is in memory only.

### General

- State is in-memory, single-process, and lost when the emulator process or
  container stops. Do not use real secrets, personal data, or production
  credentials.
- Authentication headers are accepted but signatures and policies are not
  validated. The image contains a disposable TLS key generated at build time.
- Bind and connect only over loopback. The examples use explicit
  `127.0.0.1` / `localhost` endpoints.
- The examples run producer and worker in one process for clarity; they are
  still independent SDK client calls over the network to the emulator.

### Service Bus limitations

- **Python works**: `azure-servicebus` 7.15.0 connects over plain AMQP TCP with
  the `UseDevelopmentEmulator=true` connection string and completes send,
  peek-lock receive, and complete.
- **Node is omitted**: `@azure/service-bus` 7.10.0 hangs while creating the CBS
  sender link. Its `rhea`/`rhea-promise` client waits for sender flow credit
  (`sendable`) after attach, while the emulator's attach response does not
  grant initial link credit to a remote sender. Frame capture against the
  current image confirms the client stops after receiving the CBS attach.
- **.NET is omitted**: `Azure.Messaging.ServiceBus` 7.21.0 fails the SASL
  handshake with `None of the server sasl-mechanisms ([ANONYMOUS]) are
  supported by the client (MSSBCBS)`. The emulator only offers SASL
  `ANONYMOUS`, which the Python SDK uses.
- Service Bus in the emulator also has no TLS, WebSockets, admin/entity delete
  API, queue-level TTL/dead-letter policy configuration, duplicate detection,
  filters, or partitioning. Queues/topics/subscriptions auto-create on first
  use; default message lock is 30 seconds unless overridden by environment
  variables.
- Only Python covers Service Bus in these examples; the other services are
  covered in all three languages.

### Key Vault limitations

- Secrets only; no keys, certificates, RBAC, managed identities, or Azure CLI
  auth.
- The local HTTPS certificate is self-signed and disposable. Delete
  `keyvault/.runtime/{cert,key}.pem` only if you intend to regenerate it.
- The Node and .NET examples disable challenge-resource domain verification
  (`disableChallengeResourceVerification` / `DisableChallengeResourceVerification`)
  because the emulator's loopback challenge suffix is rejected by those SDKs'
  strict domain check. This is safe only for the local emulator.
- Soft-deleted secrets are immediately visible to recovery/purge and are not
  auto-purged. The examples purge their secret during cleanup.
- No persistence across restarts; single secret version model per name as
  implemented by the emulator.

### Storage limitations (Blob, Queue, Table)

- All three use path-style account URLs
  (`http://127.0.0.1:<port>/devstoreaccount1`) and per-account in-memory
  isolation. Shared key/SAS signatures are not validated.
- Blob: examples use block-blob upload, metadata, download, and container
  delete. The emulator also supports append/page blobs, ranges, tags, ACLs as
  test data, and Data Lake; not every Azure storage feature is implemented.
- Queue: examples use queue create, message send, receive with visibility
  timeout, and delete. Visibility timeouts, TTL, pop receipts, peek, update,
  and clear are supported; no external persistence.
- Table: examples use table create, entity create, merge upsert, point get,
  query, and table delete. The .NET example stores `Amount` as a string
  because the current image's typed `Edm.Double` annotation response caused a
  `Double.Parse` error in `Azure.Data.Tables`; Python and Node store it as a
  number. Stored access policies and service analytics/CORS properties are not
  implemented.

### Cosmos DB limitations

- Python and Node use the gateway with the standard emulator key and run both
  point operations and a parameterized SQL query.
- The .NET example needs local compatibility settings:
  - `ConnectionMode = Gateway` and `LimitToEndpoint = true`, because the
    emulator supports the HTTP gateway only.
  - `ConsistencyLevel = Eventual` to avoid session-token lookups that fail on
    the emulator's simplified collection resource IDs (`co...`).
  - A custom `HttpClientFactory` that supplies a GUID `x-ms-activity-id`
    header. The emulator echoes a supplied activity ID, otherwise it returns a
    numeric sequence (`25`) that the .NET SDK rejects as a non-GUID.
- The .NET SQL query is omitted: the emulator's account metadata omits
  `queryEngineConfiguration`, which the .NET query pipeline requires even with
  optimistic direct execution disabled. Point upsert/read and database cleanup
  still exercise Cosmos DB natively from .NET; Python and Node demonstrate the
  SQL query path.
- Cosmos emulator limits include: only one logical partition range; a subset of
  SQL (no joins, subqueries, `GROUP BY`, UDFs, stored procedures, triggers,
  change feed, conflicts, users/permissions, or throughput management); lazy
  TTL expiry; single-partition-only queries can be routed but cross-partition
  query features are limited; continuation tokens are opaque local offsets;
  batch support uses a simplified response shape.

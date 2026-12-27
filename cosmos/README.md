# Azure Cosmos DB for NoSQL emulator

A small in-memory Cosmos DB for NoSQL gateway API written in Blood for local
integration tests with the official `azure-cosmos` Python SDK. State lives only
in memory and is cleared when the process exits. No external runtime, proxy, or
native database is used.

The standalone server listens on `http://127.0.0.1:8081` by default. It also
exposes the `cosmos` package functions used by the shared single-process
emulator (`Server.new`, `accept_all`, `on_client`, `configured_host`, and
`configured_port`), with poll tokens `fd + 1` just like `files/main.blood`.

## Build and run

Requirements: Blood 0.0.25+ on `PATH` (or `BLOOD=/path/to/blood`) and Bash.

```sh
bash cosmos/run.sh                       # 127.0.0.1:8081
bash cosmos/run.sh 8081                  # positional port
bash cosmos/run.sh --host 127.0.0.1 --port 8081
COSMOS_HOST=0.0.0.0 COSMOS_PORT=8081 bash cosmos/run.sh
```

`run.sh` builds `cosmos/build/cosmos-server` on first use or when a `.blood`
source is newer than the binary.

| Setting | Default | Purpose |
| --- | --- | --- |
| `COSMOS_HOST` / `--host` | `127.0.0.1` | IPv4 bind address |
| `COSMOS_PORT` / `--port` | `8081` | TCP port (fallback: `PORT`) |
| positional port | — | `run.sh 8081` sets `COSMOS_PORT` |
| `BLOOD` | `blood` on `PATH` or `~/.blood/bin/blood` | Blood compiler |

## Use with the Python SDK

```python
from azure.cosmos import CosmosClient, PartitionKey

KEY = "C2y6yDjf5/R+ob0N8A7Cgv30VRDJIWEHLM+4QDU5DE2nQ9nDuVTqobD4b8mGGyPMbIZnqyMsEcaGQy67XIw/Jw=="
client = CosmosClient("http://127.0.0.1:8081", credential=KEY)

db = client.create_database_if_not_exists("demo")
container = db.create_container_if_not_exists(
    "items", partition_key=PartitionKey(path="/pk")
)
container.create_item({"id": "a", "pk": "p1", "value": 1})
print(container.read_item("a", "p1"))
print(list(container.query_items(
    "SELECT * FROM c WHERE c.pk = @pk", parameters=[{"name": "@pk", "value": "p1"}],
    enable_cross_partition_query=True,
)))
```

Authentication headers are accepted but not verified; use any disposable test
key. Gateway discovery (`GET /`) returns local writable and readable locations
pointing at the requested host and port.

## Supported API

- Gateway discovery and routing: `GET /` account/media/location metadata,
  database-account health requests, container `pkranges` feed with a complete
  single range, partition-key point operations, and single-partition query
  filtering.
- Databases and containers: create, read, replace, delete, list/query feeds,
  existence conflicts, missing-resource `404`s, default container properties,
  and replace without deleting items.
- Items: create, read, replace, upsert, delete, list feed, and SQL query;
  partitioned lookup by `id` plus logical partition key (including same `id` in
  different partitions), hierarchical `MultiHash` partition keys, and
  delete-all-items by partition key.
- Typed JSON: documents and projections preserve strings (including Unicode),
  integers/decimals, booleans, `null`, nested objects, arrays, and empty
  containers, plus Cosmos system fields (`_rid`, `_self`, `_etag`, `_ts`, and
  `_attachments`).
- ETags and preconditions: quoted ETags change on every write; `If-Match` and
  `If-None-Match` (including `*`) work for point reads, replaces, upserts,
  deletes, patches, container/database replacements and deletes, and batch item
  operations. Conditional reads can return `304`; failed write preconditions
  return `412`.
- SQL queries: parameterized queries (`@name`), `SELECT *`, projections,
  aliases, `SELECT VALUE`, `DISTINCT`, `TOP`, `OFFSET`/`LIMIT`, `WHERE`, `ORDER
  BY` (multiple keys and `ASC`/`DESC`), comparisons, boolean and arithmetic
  operators, `IN`, `BETWEEN`, `LIKE`, `IS NULL`/`IS DEFINED`, array literals,
  common string/numeric/array functions, and aggregates (`COUNT`, `SUM`, `MIN`,
  `MAX`, `AVG`) with or without `VALUE`.
- Feed pagination: `x-ms-max-item-count`, `x-ms-continuation`, page iterators
  (`by_page`) for database/container/item feeds and queries, and continuation
  tokens across pages.
- Patch: `add`, `set`, `replace`, `remove`, `incr`, `move`, and `copy` with
  nested object/array paths, array append (`/-`), JSON Pointer escaping, and
  conditional `filter_predicate` (`from c where ...` or a bare predicate).
- Transactional batches: `execute_item_batch` create/upsert/read/replace/patch/
  delete operations, per-operation ETags, same-partition validation, atomic
  rollback on failure, `424` failed-dependency responses, and
  `CosmosBatchOperationError` index reporting.
- TTL: container `defaultTtl` and item `ttl` (including `ttl: -1` override), with
  lazy expiration applied on the next request.
- Errors: Cosmos JSON error bodies and `x-ms-error-code` headers for malformed
  JSON, invalid/missing ids, missing databases/containers/items, conflicts,
  bad requests, invalid queries, precondition failures, wrong HTTP methods, and
  unsupported routes.

## Tests

The pytest suite starts the standalone server through `run.sh` on an ephemeral
port and uses the `azure-cosmos` SDK from the repository's `.venv`:

```sh
.venv/bin/python -m pytest -q cosmos/tests
```

To run against an already-running standalone server or the shared monolith
container, set `TEST_COSMOS_PORT`:

```sh
TEST_COSMOS_PORT=8081 .venv/bin/python -m pytest -q cosmos/tests
```

The suite uses unique database names per test and deletes them afterwards, so it
can be reused against a long-lived test endpoint.

## Limitations

- State is in memory only, single-process, and not persisted.
- Only one logical routing range is advertised; no physical partition splits,
  merges, change feed, or multi-region failover.
- Authentication/authorization signatures are not verified.
- Not implemented: stored procedures, triggers, user-defined functions,
  conflicts API, users/permissions, attachments/media, offers/throughput
  management, unique-key enforcement, indexing-policy enforcement, computed
  properties, vector/full-text/hybrid search, and cross-account paths.
- SQL support is a practical subset for SDK tests: joins, subqueries, `GROUP
  BY`, `HAVING`, object constructors, user-defined functions, spatial/vector
  functions, and some built-in functions are not implemented. Unsupported SQL
  returns `400 BadRequest` rather than silently returning wrong rows.
- TTL expiration is applied lazily when requests arrive; no background timer
  removes expired items.
- Batch responses use the gateway's JSON operation-response array shape; the
  full Cosmos multipart response format and nonzero `continue-on-error` batches
  are not emulated.
- Continuation tokens are opaque local offsets and are not valid across server
  restarts.

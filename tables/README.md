# Azure Table Storage emulator

A small, fast, in-memory Azure Table Storage server written in Blood for local
integration tests with the official `azure-data-tables` Python SDK. State lives
only in memory and disappears when the process exits.

The default address is `http://127.0.0.1:10002` (Azurite's table port) using
Azurite-style path accounts:

```text
http://127.0.0.1:10002/devstoreaccount1
```

Any account path segment is accepted and accounts are isolated from each other,
for example `http://127.0.0.1:10002/account-a`. Authentication headers are
accepted but not validated, so disposable development credentials work.

## Build and run

Requirements: Blood 0.0.26+ on `PATH` (or `BLOOD=/path/to/blood`) and Bash. No
native FFI or extra libraries are used.

```sh
bash tables/run.sh                       # 127.0.0.1:10002
bash tables/run.sh 10002                 # positional port
bash tables/run.sh --host 127.0.0.1 --port 10002
make run-tables                          # from repository root
```

`run.sh` builds `tables/main.blood` on first use (or when a `.blood` source is
newer than the binary), then runs it.

| Setting | Default | Purpose |
| --- | --- | --- |
| `TABLES_HOST` / `--host` | `127.0.0.1` | IPv4 bind address |
| `TABLES_PORT` / `--port` | `10002` | TCP port (fallback: `PORT`) |
| positional port | — | `run.sh 10002` sets `TABLES_PORT` |
| `BLOOD` | `blood` on `PATH` or `~/.blood/bin/blood` | Blood compiler used to build |

## Use with the Python SDK

```python
from azure.core.credentials import AzureNamedKeyCredential
from azure.data.tables import TableClient

key = ("Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/"
       "K1SZFPTOtr/KBHBeksoGMGw==")
endpoint = "http://127.0.0.1:10002/devstoreaccount1"
credential = AzureNamedKeyCredential("devstoreaccount1", key)
table = TableClient(endpoint, "mytable", credential=credential)
table.create_table()
table.create_entity({"PartitionKey": "p", "RowKey": "r", "name": "value"})
print(table.get_entity("p", "r").metadata["etag"])
```

## Supported API

- Tables: create, delete, list/query with `$filter` (`TableName` comparisons),
  `$top`, and continuation pagination; duplicate and missing table errors.
- Entities: insert, get, update/upsert with merge (`PATCH`) or replace (`PUT`),
  delete, typed `Edm` properties (`String`, `Boolean`, `Int32`, `Int64`,
  `Double`, `DateTime`, `Guid`, `Binary`), unicode values, and escaped keys.
- Queries: OData-like `$filter` with `eq`, `ne`, `gt`, `ge`, `lt`, `le`, `and`,
  `or`, `not`, parentheses, typed literals (`datetime'...'`, `guid'...'`,
  `X'...'`, `L` int64 suffix), and common string functions (`startswith`,
  `endswith`, `substringof`, `contains`, `length`, `tolower`, `toupper`,
  `trim`, `concat`). `$select` projection is supported.
- Pagination: `$top` (capped at 1000 per page), sorted by `PartitionKey` then
  `RowKey`, with `x-ms-continuation-NextPartitionKey`,
  `x-ms-continuation-NextRowKey`, and `x-ms-continuation-NextTableName`.
- ETags: weak `W/"datetime'...'"` entity ETags, unique on every write,
  `If-Match` / `If-None-Match` conditions, `304` conditional GET, `412`
  condition failures, and `204`/`201` responses with `ETag` headers.
- Batches: `POST /<account>/$batch` multipart changeset transactions with up to
  100 insert/upsert/update/delete operations, same-table/same-partition
  validation, atomic rollback on any failure, nested multipart responses, and
  `TableTransactionError` index reporting.
- Errors: Azure `{"odata.error": {...}}` JSON for malformed JSON, missing keys
  or required headers, invalid property types/annotations, duplicate
  properties, size/property limits, missing tables/entities, conflicts,
  preconditions, wrong methods, and unsupported routes. `Prefer:
  return-no-content` and `return-content` are honored on insert.

Stored access policies and service-level analytics/CORS properties are not
implemented.

## Tests

The pytest suite starts the standalone server through `run.sh` on an ephemeral
port and uses the actual `azure-data-tables` SDK plus raw HTTP checks:

```sh
make test-tables
# or
.venv/bin/python -m pytest -q tables/tests
```

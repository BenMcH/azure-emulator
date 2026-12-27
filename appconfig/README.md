# App Configuration emulator

A small, fast, in-memory Azure App Configuration data-plane server written in
Blood. It is meant for local integration tests of the official Python SDK
(`azure-appconfiguration`). State lives only in memory and is cleared when the
process exits.

## Run

```sh
bash appconfig/run.sh
```

`run.sh` builds `appconfig/main.blood` on first use (or when a `.blood` file is
newer than the binary) and then runs the standalone server. The default listen
address is `http://127.0.0.1:18082`.

Environment variables:

| Variable | Default | Purpose |
| --- | --- | --- |
| `APPCONFIG_PORT` | `18082` (fallback: `PORT`) | TCP port to listen on |
| `APPCONFIG_HOST` | `127.0.0.1` | IPv4 address to bind |
| `BLOOD` | `blood` on `PATH` or `~/.blood/bin/blood` | Blood compiler used to build |

A port can also be passed as the first argument to `run.sh`:

```sh
bash appconfig/run.sh 18082
```

## Use from the Python SDK

The emulator accepts signed requests and does not validate the HMAC credential,
so any disposable connection string works:

```python
import base64
from azure.appconfiguration import AzureAppConfigurationClient

secret = base64.b64encode(b"local-secret").decode()
client = AzureAppConfigurationClient.from_connection_string(
    f"Endpoint=http://127.0.0.1:18082;Id=local;Secret={secret}"
)
```

## Supported API

- Key-values: `GET`, `HEAD`, `PUT`, `DELETE` on `/kv` and `/kv/{key}`
- Labels: `/labels` listing with name wildcards
- Keys: `/keys` listing with name wildcards
- Listing filters: key patterns, label patterns, `\0` (no label), comma lists,
  tag filters, `$select`, and labels attached to settings
- Revisions: `/revisions` with key, label, and tag filters
- Snapshots: create, get, list, archive, recover, conditional snapshot checks,
  and reading key-values from an immutable snapshot with `snapshot_name`
- ETags and preconditions: `ETag` headers, `If-Match`, `If-None-Match`, `412`
  conflicts, `304` not modified, conditional list/HEAD checks, and per-revision
  entity tags
- Locks: `PUT`/`DELETE` on `/locks/{key}`, `locked`/`read_only` state, and `409`
  `application/problem+json` errors for writes to locked settings
- Errors: `400` validation/JSON problems, `404` missing resources, `405` wrong
  methods, `409` locked resources, `412` failed preconditions
- `Sync-Token` response headers and `x-ms-request-id`

Time-travel (`Accept-Datetime`) and pagination are not implemented.

## Tests

From the repository root, using the prepared `.venv`:

```sh
.venv/bin/python -m pytest -q appconfig/tests
```

The suite starts the real standalone service via `appconfig/run.sh` on an
ephemeral port and exercises the public `azure-appconfiguration` Python SDK,
including raw HTTP checks for ETag headers and error responses.

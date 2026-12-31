# Azure Queue Storage emulator

Small, fast, in-memory Azure Queue Storage server written in Blood. State is
process-local and disappears on restart. Accounts are isolated by the first
path segment, so Azurite-style path URLs work out of the box:

```text
http://127.0.0.1:10001/devstoreaccount1/my-queue
```

The default bind address is `127.0.0.1:10001` (Azurite's queue port). Any
account path segment is accepted, e.g. `http://127.0.0.1:10001/account-a`.
The standard `UseDevelopmentStorage=true` connection string works against the
default address.

## Build and launch

Requirements: Blood 0.0.27+ on `PATH` (or `BLOOD=/path/to/blood`) and Bash.
No native FFI or extra libraries are used.

Build manually:

```sh
cd queues
mkdir -p build
blood build queues.main -o build/queues-server
```

`run.sh` builds automatically when the binary is missing or older than a
`.blood` source, then launches it:

```sh
bash queues/run.sh                       # 127.0.0.1:10001
bash queues/run.sh 10002                 # positional port
bash queues/run.sh --host 0.0.0.0 --port 10001
make run-queues                          # from repository root
```

Configuration:

| Setting | Default | Purpose |
| --- | --- | --- |
| `QUEUES_HOST` / `--host` | `127.0.0.1` | IPv4 bind address (`0.0.0.0` in containers) |
| `QUEUES_PORT` / `--port` | `10001` | TCP port (also accepts `PORT` fallback) |
| positional port | — | `run.sh 10002` sets `QUEUES_PORT` |
| `BLOOD` | `blood` on `PATH` | Path to the Blood compiler |

For Docker, bind the listener to all interfaces and publish the port:

```sh
docker run --rm -p 10001:10001 \
  -e QUEUES_HOST=0.0.0.0 -e QUEUES_PORT=10001 \
  <image-with-queues-build>
```

`queues-server --help` prints the built-in usage and `--version` prints the
service version.

## SDK connection

Use the real `azure-storage-queue` SDK with a path-style account URL and the
standard Azurite development key (authentication is accepted but not checked
by this local emulator):

```python
from azure.storage.queue import QueueServiceClient

key = ("Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/"
       "K1SZFPTOtr/KBHBeksoGMGw==")
service = QueueServiceClient(
    "http://127.0.0.1:10001/devstoreaccount1",
    credential={"account_name": "devstoreaccount1", "account_key": key},
)
queue = service.get_queue_client("my-queue")
queue.create_queue(metadata={"owner": "tests"})
queue.send_message("hello")
print(queue.receive_message().content)
```

## Supported operations

- Queue create/delete, get properties, and replace metadata.
- List queues with prefix filter, metadata inclusion, and `maxresults` /
  `marker` pagination.
- Messages: send (with visibility timeout and TTL, including `-1` infinite),
  receive, peek, update content/visibility, delete, and clear.
- Visibility timeouts, TTL expiry, dequeue counts, opaque pop receipts with
  mismatch errors, FIFO ordering, approximate message counts, and Azure XML
  error responses (`QueueNotFound`, `MessageNotFound`, `PopReceiptMismatch`,
  `MessageTooLarge`, `InvalidXmlDocument`, query range errors, etc.).
- Account isolation across path-style account prefixes.

## Tests

The pytest suite starts the real server through `run.sh` and uses the actual
`azure-storage-queue` SDK:

```sh
make test-queues
# or
.venv/bin/python -m pytest -q queues/tests
```

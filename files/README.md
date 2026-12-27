# Azure Files emulator

A small, fast, in-memory Azure Files (File Share) REST server written in
[Blood](https://github.com/anomalyco/blood). All state is held in memory and
is discarded when the process stops. It is intended for local integration tests
with the official `azure-storage-file-share` Python SDK.

## Build

Requirements: the Blood compiler on `PATH` (or `BLOOD=/path/to/blood`) and
Clang 16+ as required by Blood.

```sh
cd files
blood build files.main -o build/files-server
```

`run.sh` performs the same build automatically and rebuilds when a `.blood`
source file is newer than the binary.

## Run

```sh
./run.sh
```

By default the server listens on `127.0.0.1:10003` (loopback only).

Configuration:

| Setting | Environment variable | Command-line flag | Default |
| --- | --- | --- | --- |
| Bind host | `FILES_HOST` | `--host ADDR` | `127.0.0.1` |
| Bind port | `FILES_PORT` (or `PORT`) | `--port PORT` | `10003` |

Examples:

```sh
FILES_HOST=127.0.0.1 FILES_PORT=10003 ./run.sh
./run.sh --host 0.0.0.0 --port 10003
./run.sh 10003
```

For Docker or another container, bind all interfaces and publish the port:

```sh
docker build -t azure-files-emulator .
# or mount the compiled binary / source into your own image
docker run --rm -p 10003:10003 -e FILES_HOST=0.0.0.0 -e FILES_PORT=10003 azure-files-emulator
```

A minimal Dockerfile takes the compiled binary from `build/files-server`:

```dockerfile
FROM debian:bookworm-slim
COPY files/build/files-server /usr/local/bin/files-server
ENV FILES_HOST=0.0.0.0 FILES_PORT=10003
EXPOSE 10003
ENTRYPOINT ["/usr/local/bin/files-server"]
```

(If you prefer to build inside the image, install Blood and Clang, copy `files/`,
run `blood build files.main -o /usr/local/bin/files-server`, and use the same
entrypoint and environment variables.)

## SDK usage

The emulator uses **path-style account URLs**: the first path segment is the
storage account name, followed by the share and path. Accounts are isolated
from one another, so the same share/directory/file names can be used in
different accounts.

```python
import base64
from azure.storage.fileshare import ShareServiceClient

key = base64.b64encode(b"local-test-key").decode()
client = ShareServiceClient("http://127.0.0.1:10003/myaccount", credential=key)
share = client.create_share("myshare")
```

Use plain HTTP with the loopback address or a local container address. Shared
key / SAS signatures are accepted but not validated; any non-empty credential
works. Use disposable test data only.

## Supported API surface

* **Service**: list shares (prefix, marker, results-per-page pagination,
  optional metadata), get/set service properties.
* **Share**: create, get properties, delete, set metadata, set properties
  (quota, access tier), create snapshot, share statistics, ACL read/write.
* **Directory**: create, get properties, delete (rejects non-empty
  directories), set metadata, set properties (attributes), list files and
  directories (prefix, pagination, nested/encoded directory paths).
* **File**: create/replace (including initial data and metadata/content
  settings), get properties (`HEAD`), delete, upload range (`x-ms-write:
  update` and `clear`), clear range, get/list ranges (with offset/length),
  full and partial downloads (`Range`/`x-ms-range`), set metadata, set HTTP
  headers (including clearing omitted Content-* properties when any are set),
  resize, upload/download multi-chunk files.
* **Errors**: Azure Storage XML error bodies with `x-ms-error-code` and matching
  HTTP statuses (`ShareNotFound`, `ShareAlreadyExists`, `ParentNotFound`,
  `ResourceNotFound`, `ResourceAlreadyExists`, `DirectoryNotEmpty`,
  `InvalidRange`, `InvalidInput`, `UnsupportedHttpVerb`, etc.), including
  condition/range failures mapped to SDK exceptions.

State is per-account and per-share. File content and range maps are updated in
place in memory; no external services or native dependencies are used beyond
Blood's standard library and OS sockets.

## Tests

The pytest suite uses the real `azure-storage-file-share` SDK and launches the
server through `run.sh` on a free loopback port:

```sh
# from the repository root, using the existing root virtualenv
.venv/bin/python -m pytest -q files/tests

# or from files/
../.venv/bin/python -m pytest -q tests
```

The suite covers share/directory/file CRUD, account isolation, metadata and
content headers, listing and pagination, partial and full ranges, multi-chunk
uploads/downloads, empty files, snapshots, service properties, and error cases.

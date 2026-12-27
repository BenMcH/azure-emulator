# Azure Key Vault secrets emulator (Blood)

A small, fast, in-memory emulator of the Azure Key Vault **secrets** data plane, implemented in
[Blood](https://github.com/anomalyco/blood) and compatible with the official Python
[`azure-keyvault-secrets`](https://pypi.org/project/azure-keyvault-secrets/) SDK.

It speaks the real Key Vault HTTPS API, including the bearer-token challenge handshake, secret
versions, metadata/tags, soft delete/recover/purge, and backup/restore. All state is kept in memory
and is lost when the process exits.

## Quick start

```sh
./run.sh
```

The server listens on `https://127.0.0.1:8443` by default and prints its listening URL. A
self-signed local certificate (`CN=127.0.0.1`, SAN `localhost`/`127.0.0.1`) is generated on first
start under `.runtime/` with the `openssl` CLI.

Environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `KEYVAULT_PORT` | `8443` | HTTPS port to expose. Use `0` to pick an ephemeral port; the chosen URL is printed. |
| `KEYVAULT_HOST` | `127.0.0.1` | IPv4 address for the HTTPS listener. |
| `KEYVAULT_BACKEND_PORT` | ignored | Accepted for backwards compatibility; direct TLS has no internal backend listener. |

`run.sh` is a single-process launcher with no Python dependency. It builds the Blood binary on
demand (`blood build keyvault.main --release --opt=z -o .build/keyvault`) and `exec`s it with the
certificate paths. `run.sh` appends `/usr/lib` to `LD_LIBRARY_PATH` so relocated Linux loaders can
find the system OpenSSL shared libraries.

### Python SDK example

```python
from azure.core.credentials import AccessToken
from azure.keyvault.secrets import SecretClient


class LocalCredential:
    def get_token(self, *scopes, **kwargs):
        return AccessToken("emulator-token", 4_000_000_000)


client = SecretClient(
    vault_url="https://127.0.0.1:8443",
    credential=LocalCredential(),
    connection_verify=False,  # or ".runtime/cert.pem" to verify the local certificate
)

client.set_secret("db-password", "s3cret", tags={"env": "dev"})
print(client.get_secret("db-password").value)
```

Any non-empty bearer token is accepted; no real identity provider is needed. The generated local
certificate is a self-signed CA for `127.0.0.1`/`localhost`, so
`connection_verify=".runtime/cert.pem"` validates normally without disabling TLS verification.

## Build

Requirements:

- Linux with Blood (tested with 0.0.25) and its Clang toolchain; Bash 4.3+ and `find` for `run.sh`.
- System OpenSSL shared library at runtime (`libssl.so.4`, `.so.3`, `.so.1.1`, or unversioned
  `libssl.so`; loaded dynamically by `tls_shim.c`). No OpenSSL headers or `-dev` package are needed
  to build, because the tiny shim resolves the standard OpenSSL C symbols with `dlsym`.
- `openssl` CLI only when generating the local certificate on first run.
- Python is only needed for the pytest SDK tests/benchmark, not for running the emulator.

Build manually from this directory:

```sh
blood build keyvault.main --release --opt=z -o .build/keyvault
```

The resulting binary is **463,792 bytes (~453 KiB)** with Blood 0.0.25 on x86-64 Linux (default
`blood build` without size optimisation is larger). It dynamically links only `libdl` and
`libc`; OpenSSL is loaded from the system at startup. The old Python TLS proxy is gone.

## Architecture

- `kv.blood` — in-memory secret store, version management, JSON responses, and Key Vault REST
  behavior.
- `server.blood` — HTTPS listener, non-blocking TLS event-loop handlers, HTTP/1.1
  parsing/routing, and the `keyvault` program entry point. The module also exports
  `Server.new(cert, key)`, `accept_all`, `on_client`, and `Server.conns` for the shared monolith
  event loop; client descriptors use poll tokens `fd + 1` and require the `keyvault.OpenSsl` FFI
  service (with `allow_ffi: true` on the dependent package).
- `tls.blood` and `tls_shim.c` — thin non-blocking OpenSSL bindings. OpenSSL performs the TLS 1.2+
  handshake, certificate parsing, and all cryptography; the shim loads `libssl`, forwards calls,
  and returns WANT_READ / WANT_WRITE status for the event loop.
- `run.sh` — standalone launcher: builds the binary if needed, creates the local certificate, and
  `exec`s the Blood server directly. No proxy process or Python runtime is involved.
- `tests/` — pytest integration tests/benchmark using the real `azure-keyvault-secrets` SDK.

## Supported API

Base path matches Azure Key Vault: `/secrets/...` and `/deletedsecrets/...` with `api-version`
ignored. The SDK's current default API version (`2026-04-01`) and older supported versions work.

- `PUT /secrets/{name}` — create secret or new version; supports `value`, `tags`, `contentType`,
  `attributes.enabled`, `attributes.nbf`, `attributes.exp`
- `GET /secrets/{name}` and `GET /secrets/{name}/{version}` — get latest or a specific version
  (including unix-timestamp attributes; disabled/expired/not-yet-active checks)
- `PATCH /secrets/{name}` and `PATCH /secrets/{name}/{version}` — update tags, content type,
  enabled/not-before/expires without changing the value
- `DELETE /secrets/{name}` — soft delete returned as a `DeletedSecretBundle` with `recoveryId`,
  `deletedDate`, and `scheduledPurgeDate` (immediately pollable)
- `GET /secrets` — list secret metadata (versionless ids, tags, attributes, no values)
- `GET /secrets/{name}/versions` — list all versions with versioned ids
- `GET /deletedsecrets` and `GET /deletedsecrets/{name}` — list/get deleted secrets
- `POST /deletedsecrets/{name}/recover` — recover a deleted secret with all versions
- `DELETE /deletedsecrets/{name}` — purge permanently (`204 No Content`)
- `POST /secrets/{name}/backup` and `POST /secrets/restore` — opaque backup/restore of all versions
- `GET /` — simple health response
- `WWW-Authenticate: Bearer authorization="...", resource="..."` challenge on unauthenticated
  requests; any `Authorization: Bearer <token>` is accepted afterwards

Error bodies use the Key Vault shape `{"error":{"code":"...","message":"..."}}`, including
`SecretNotFound` (404), `SecretDisabled` / `SecretExpired` / `SecretNotActive` (403),
`BadParameter` (400), and `Conflict` (409).

### Notes and limitations

- Use `https://127.0.0.1:<port>` with the default `verify_challenge_resource=True`; the emulator
  derives a challenge resource suffix that satisfies the SDK's local-host check. If using
  `localhost`, pass `verify_challenge_resource=False` to `SecretClient`.
- The server is single-process with a non-blocking poll event loop: TLS handshakes, decrypted
  reads, and encrypted writes may pause on WANT_READ / WANT_WRITE and resume on later poll events,
  so multiple connections can be in flight. There is no keep-alive, HTTP/2, or pipelining; clients
  should use one request per connection as the official SDK does.
- Listener supports IPv4 only; TLS is terminated directly by the Blood process with OpenSSL minimum
  protocol TLS 1.2 and OpenSSL's default cipher suite policy.
- The certificate/key under `.runtime/` are local development credentials. Delete both files to
  regenerate; they are not persisted or rotated automatically.
- Secret names must contain only ASCII letters, digits, and hyphens (max 127 chars).
- Soft-deleted secrets are immediately visible to `get_deleted_secret` / recovery pollers and are
  not auto-purged; retention is reported as 90 days.
- No persistence, RBAC, managed identities, certificates, keys, or Azure CLI auth are implemented.

## Tests

Install the test dependencies in a virtual environment and run pytest from this directory:

```sh
python3 -m venv .venv
.venv/bin/pip install -r tests/requirements.txt
.venv/bin/pytest -q tests
```

The integration test fixture starts `run.sh` with `KEYVAULT_PORT=0`, waits for the printed HTTPS
URL, and tears down the process group afterwards. The tests exercise the real SDK client
(challenge auth, set/get, versions, listing, tags/updates, disabled/expired/not-before errors,
delete/recover/purge, backup/restore, 404/409 errors, and verified TLS against the generated local
certificate). `tests/test_benchmark.py` also measures 30 quick SDK set/get round trips.

Measured on this development machine with `--release --opt=z`: 30 set+get pairs in about 1.15 s
(~26 pairs/s, ~38 ms per set+get pair, median ~38 ms). The benchmark is a smoke benchmark, not a
throughput claim.

Blood-level tests for the store and helpers are also included:

```sh
blood check
blood test
```

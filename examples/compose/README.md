# Complete Docker Compose test project

A self-contained example of a test project that starts the emulator with its
own configuration file and tests it through the official Python Azure SDKs.

The project enables only Service Bus, Key Vault, Blob Storage and Cosmos DB by
listing them in `emulator.conf`. The same file shortens Service Bus message
locks to 1200 ms, which the lock-expiry test verifies.

## Files

| File | Purpose |
| --- | --- |
| `compose.yaml` | Publishes the four listener ports on loopback and mounts the config read-only |
| `emulator.conf` | Selects enabled services, listener ports and Service Bus lock durations |
| `test_services.py` | Pytest integration tests using the native Python SDKs |
| `run.sh` | Starts Compose, copies the local Key Vault certificate and runs pytest |
| `requirements.txt` | Python test dependencies |

## Run

Build the local image once from the repository root, then run the example:

```sh
./packaging/image.sh
examples/compose/run.sh
```

To use a different local image tag:

```sh
AZURE_EMULATOR_IMAGE=azure-emulator:local examples/compose/run.sh
```

The script creates a disposable Compose project, waits for the published ports,
copies `/app/keyvault/.runtime/cert.pem` from the container for TLS
verification, runs all five tests and removes the container and certificate on
exit. `PYTHON` overrides the interpreter; otherwise the repository `.venv` or
`python3` is used.

## Use it in your own repository

Copy `compose.yaml`, `emulator.conf`, `test_services.py` and
`requirements.txt` into your project. Edit `emulator.conf` to enable only the
services you need, then add your own tests in place of `test_services.py`.

```ini
SERVICES=servicebus,blob,cosmos
SERVICEBUS_PORT=5672
BLOB_PORT=10000
COSMOS_PORT=8081
SERVICEBUS_LOCK_MS=1500
SERVICEBUS_SESSION_LOCK_MS=3000
```

Start and stop it with the usual Compose commands:

```sh
docker compose up -d
docker compose down
```

If tests run on the host, extract the certificate and export the matching
endpoint variables, or reuse the logic in `run.sh`:

```sh
docker compose cp emulator:/app/keyvault/.runtime/cert.pem /tmp/emulator-cert.pem
export EMULATOR_KEYVAULT_CA_CERT=/tmp/emulator-cert.pem
pytest -q test_services.py
```

Host port overrides (`EMULATOR_SERVICEBUS_PORT`, `EMULATOR_KEYVAULT_PORT`,
`EMULATOR_BLOB_PORT`, `EMULATOR_COSMOS_PORT`) move published ports without
editing `emulator.conf`. Changing an internal port in `emulator.conf` also
requires updating the matching Compose target. Environment variables passed to
the container override settings in `emulator.conf`.

All credentials in the tests are fake local values. The emulator holds state in
memory, so `docker compose down` discards all test data.

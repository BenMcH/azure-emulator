import contextlib
import os
import socket
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from azure.servicebus import ServiceBusClient

ROOT = Path(__file__).resolve().parents[1]
RUN_SH = ROOT / "run.sh"
KEY_NAME = "RootManageSharedAccessKey"
KEY = "SAS_KEY_VALUE"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(port: int, proc: subprocess.Popen, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"emulator exited early ({proc.returncode}): {out}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("emulator did not start listening in time")


@contextlib.contextmanager
def _run_emulator(extra_env=None):
    port = _free_port()
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [str(RUN_SH), str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        _wait_ready(port, proc)
        yield port
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _connection_string(port: int) -> str:
    return (
        f"Endpoint=sb://localhost:{port};"
        f"SharedAccessKeyName={KEY_NAME};"
        f"SharedAccessKey={KEY};"
        "UseDevelopmentEmulator=true;"
    )


@pytest.fixture(scope="session")
def emulator():
    if port := os.getenv("TEST_SERVICEBUS_PORT"):
        yield int(port)
        return
    with _run_emulator() as port:
        yield port


@pytest.fixture(scope="session")
def short_lock_emulator():
    if port := os.getenv("TEST_SHORT_LOCK_PORT"):
        yield int(port)
        return
    with _run_emulator(
        {
            "SERVICEBUS_LOCK_MS": "1200",
            "SERVICEBUS_SESSION_LOCK_MS": "1200",
        }
    ) as port:
        yield port


@pytest.fixture(scope="session")
def connection_string(emulator):
    return _connection_string(emulator)


@pytest.fixture(scope="session")
def short_lock_connection_string(short_lock_emulator):
    return _connection_string(short_lock_emulator)


@pytest.fixture()
def client(connection_string):
    with ServiceBusClient.from_connection_string(connection_string) as c:
        yield c


@pytest.fixture()
def short_lock_client(short_lock_connection_string):
    with ServiceBusClient.from_connection_string(short_lock_connection_string) as c:
        yield c


@pytest.fixture()
def suffix():
    return uuid.uuid4().hex[:10]

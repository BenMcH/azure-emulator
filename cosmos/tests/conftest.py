import os
import socket
import subprocess
import time
from pathlib import Path

import pytest
from azure.cosmos import CosmosClient

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT_KEY = (
    "C2y6yDjf5/R+ob0N8A7Cgv30VRDJIWEHLM+4QDU5DE2nQ9nDuVTqobD4b8mGGyPMbIZnqyMsEcaGQy67XIw/Jw=="
)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_port(port: int, proc: subprocess.Popen, log_path: Path) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"cosmos server exited early:\n{log_path.read_text()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"cosmos server did not listen on port {port}\n{log_path.read_text()}")


@pytest.fixture(scope="session")
def cosmos_endpoint(tmp_path_factory):
    if port := os.getenv("TEST_COSMOS_PORT"):
        yield f"http://127.0.0.1:{int(port)}"
        return
    port = free_port()
    log_path = tmp_path_factory.mktemp("cosmos") / "server.log"
    env = os.environ.copy()
    env["COSMOS_HOST"] = "127.0.0.1"
    env["COSMOS_PORT"] = str(port)
    log = log_path.open("wb")
    proc = subprocess.Popen(
        ["bash", str(ROOT / "run.sh")],
        cwd=ROOT,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        wait_for_port(port, proc, log_path)
        yield f"http://127.0.0.1:{port}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        log.close()


@pytest.fixture(scope="session")
def client(cosmos_endpoint):
    with CosmosClient(cosmos_endpoint, credential=ACCOUNT_KEY) as c:
        yield c

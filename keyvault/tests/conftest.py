import os
import re
import select
import signal
import subprocess
import time
import warnings
from pathlib import Path

import pytest
from azure.core.credentials import AccessToken
from azure.keyvault.secrets import SecretClient

ROOT = Path(__file__).resolve().parents[1]


class FakeCredential:
    """Offline TokenCredential for local integration tests."""

    def __init__(self):
        self.calls = []

    def get_token(self, *scopes, **kwargs):
        self.calls.append((scopes, kwargs))
        return AccessToken("emulator-token", int(time.time()) + 3600)


def _stop_process_group(proc):
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)


@pytest.fixture(scope="session")
def vault_url():
    if port := os.getenv("TEST_KEYVAULT_PORT"):
        yield f"https://127.0.0.1:{int(port)}"
        return
    env = os.environ.copy()
    env["KEYVAULT_PORT"] = "0"
    proc = subprocess.Popen(
        [str(ROOT / "run.sh")],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        start_new_session=True,
    )
    lines = []
    url = None
    deadline = time.time() + 120
    try:
        while time.time() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 0.2)
            if ready:
                line = proc.stdout.readline()
                if line:
                    lines.append(line.rstrip())
                    match = re.search(r"listening on (https://[^\s]+)", line)
                    if match:
                        url = match.group(1)
                        break
            if proc.poll() is not None:
                break
        if url is None:
            raise RuntimeError("keyvault server did not start:\n" + "\n".join(lines))
        yield url
    finally:
        _stop_process_group(proc)


@pytest.fixture
def credential():
    return FakeCredential()


@pytest.fixture
def client(vault_url, credential):
    warnings.filterwarnings("ignore")
    with SecretClient(
        vault_url=vault_url,
        credential=credential,
        connection_verify=False,
    ) as secret_client:
        yield secret_client

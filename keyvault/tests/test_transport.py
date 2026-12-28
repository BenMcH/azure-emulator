"""Exercise incremental TLS reads through the same endpoint as the SDK."""
import json
import os
import socket
import ssl
import uuid
from http.client import HTTPResponse
from pathlib import Path
from urllib.parse import urlsplit


def test_fragmented_secret_write_round_trips_through_sdk(vault_url, client):
    endpoint = urlsplit(vault_url)
    certificate = os.getenv("TEST_KEYVAULT_CERT") or Path(__file__).parents[1] / ".runtime/cert.pem"
    context = ssl.create_default_context(cafile=str(certificate))
    name = f"fragmented-{uuid.uuid4().hex}"
    value = "local-🔑-test"
    body = json.dumps({"value": value}, ensure_ascii=False).encode()
    split_at = body.index("🔑".encode()) + 1
    with socket.create_connection((endpoint.hostname, endpoint.port), timeout=5) as connection:
        with context.wrap_socket(connection, server_hostname=endpoint.hostname) as secure:
            secure.sendall(f"PUT /secrets/{name}?api-version=7.4 HTTP/1.1\r\nHost: {endpoint.netloc}\r\n".encode())
            secure.sendall(b"Authorization: Bearer emulator-token\r\nContent-Type: application/json\r\n")
            secure.sendall(f"Content-Length: {len(body)}\r\n\r\n".encode() + body[:split_at])
            secure.sendall(body[split_at:])
            with HTTPResponse(secure) as response:
                response.begin()
                assert response.status == 200
                assert json.loads(response.read())["value"] == value
    assert client.get_secret(name).value == value

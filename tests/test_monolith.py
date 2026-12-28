import os
import socket
from contextlib import ExitStack
from http.client import HTTPResponse

import requests
import pytest


@pytest.mark.skipif(not {"TEST_BLOB_PORT", "TEST_APPCONFIG_PORT"} <= os.environ.keys(), reason="requires make test-monolith")
def test_partial_blob_upload_does_not_block_appconfig():
    with socket.create_connection(("127.0.0.1", int(os.environ["TEST_BLOB_PORT"])), timeout=2) as upload:
        upload.sendall(
            b"PUT /devstoreaccount1/example/file HTTP/1.1\r\nHost: localhost\r\n"
            b"Content-Length: 1000\r\nExpect: 100-continue\r\n\r\n"
        )
        assert b"100 Continue" in upload.makefile("rb").readline()
        upload.sendall(b"partial")
        port = os.environ["TEST_APPCONFIG_PORT"]
        response = requests.get(f"http://127.0.0.1:{port}/kv", timeout=2)
        assert response.status_code == 200


@pytest.mark.skipif(not {"TEST_KEYVAULT_PORT", "TEST_APPCONFIG_PORT"} <= os.environ.keys(), reason="requires make test-monolith")
def test_partial_tls_handshake_does_not_block_appconfig():
    with socket.create_connection(("127.0.0.1", int(os.environ["TEST_KEYVAULT_PORT"])), timeout=2) as peer:
        peer.sendall(b"\x16\x03\x01\x00\x80\x01")
        port = os.environ["TEST_APPCONFIG_PORT"]
        assert requests.get(f"http://127.0.0.1:{port}/kv", timeout=2).status_code == 200


HTTP_ROUTES = {
    "BLOB": ("/devstoreaccount1?comp=list", b"<Containers"),
    "FILES": ("/devstoreaccount1?comp=list", b"<Shares"),
    "QUEUES": ("/devstoreaccount1?comp=list", b"<Queues"),
    "TABLES": ("/devstoreaccount1/Tables", b'"value"'),
    "COSMOS": ("/", b'"writableLocations"'),
    "APPCONFIG": ("/kv", b'"items"'),
}


@pytest.mark.skipif(
    not all(f"TEST_{service}_PORT" in os.environ for service in HTTP_ROUTES),
    reason="requires all HTTP listeners",
)
def test_interleaved_requests_stay_on_their_original_listener():
    # Leave each request incomplete until all listeners have accepted traffic.
    # Repeat to exercise descriptor reuse after the first batch closes.
    for _ in range(3):
        with ExitStack() as sockets:
            pending = []
            for service, (path, marker) in HTTP_ROUTES.items():
                port = int(os.environ[f"TEST_{service}_PORT"])
                client = sockets.enter_context(socket.create_connection(("127.0.0.1", port), timeout=3))
                client.sendall(f"GET {path} HTTP/1.1\r\nHost: localhost:{port}\r\n".encode())
                pending.append((client, service, marker))

            for client, service, marker in reversed(pending):
                client.sendall(b"\r\n")
                with HTTPResponse(client) as response:
                    response.begin()
                    body = response.read()
                    assert response.status == 200, (service, body[:250])
                    assert marker in body, (service, body[:250])

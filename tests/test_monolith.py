import os
import socket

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

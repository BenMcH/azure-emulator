"""Integration tests for a Docker Compose project using azure-emulator.

The emulator configuration is in emulator.conf and mounted read-only by
compose.yaml. tests exercise the configured services through the official
Python Azure SDKs with disposable local credentials.
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timezone

import pytest
from azure.core.credentials import AccessToken
from azure.cosmos import CosmosClient, PartitionKey
from azure.keyvault.secrets import SecretClient
from azure.servicebus import ServiceBusClient, ServiceBusMessage
from azure.servicebus.exceptions import MessageLockLostError
from azure.storage.blob import BlobServiceClient

ACCOUNT = "devstoreaccount1"
STORAGE_KEY = (
    "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/"
    "K1SZFPTOtr/KBHBeksoGMGw=="
)
COSMOS_KEY = (
    "C2y6yDjf5/R+ob0N8A7Cgv30VRDJIWEHLM+4QDU5DE2nQ9nDuVTqobD4b8mGGyPMbIZ"
    "nqyMsEcaGQy67XIw/Jw=="
)


def unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class LocalTokenCredential:
    """Offline TokenCredential accepted by the local Key Vault listener."""

    def get_token(self, *scopes, **kwargs) -> AccessToken:
        return AccessToken("emulator-token", int(time.time()) + 3600)


@pytest.fixture(scope="session")
def blob_endpoint() -> str:
    return os.getenv(
        "EMULATOR_BLOB_ENDPOINT",
        f"http://127.0.0.1:{os.getenv('EMULATOR_BLOB_PORT', '10000')}/{ACCOUNT}",
    ).rstrip("/")


@pytest.fixture(scope="session")
def keyvault_url() -> str:
    return os.getenv(
        "EMULATOR_KEYVAULT_URL",
        f"https://127.0.0.1:{os.getenv('EMULATOR_KEYVAULT_PORT', '8443')}",
    ).rstrip("/")


@pytest.fixture(scope="session")
def keyvault_ca_cert() -> str:
    path = os.getenv("EMULATOR_KEYVAULT_CA_CERT", "")
    if not path:
        raise RuntimeError(
            "EMULATOR_KEYVAULT_CA_CERT is not set. Run ./run.sh or copy the "
            "container certificate to a file and point this variable at it."
        )
    return path


@pytest.fixture(scope="session")
def cosmos_endpoint() -> str:
    return os.getenv(
        "EMULATOR_COSMOS_ENDPOINT",
        f"http://127.0.0.1:{os.getenv('EMULATOR_COSMOS_PORT', '8081')}",
    ).rstrip("/")


@pytest.fixture(scope="session")
def servicebus_port() -> int:
    return int(os.getenv("EMULATOR_SERVICEBUS_PORT", "5672"))


@pytest.fixture(scope="session")
def servicebus_connection_string(servicebus_port: int) -> str:
    return (
        f"Endpoint=sb://localhost:{servicebus_port};"
        "SharedAccessKeyName=RootManageSharedAccessKey;"
        "SharedAccessKey=SAS_KEY_VALUE;UseDevelopmentEmulator=true;"
    )


def test_blob_round_trip(blob_endpoint: str) -> None:
    root = blob_endpoint.rsplit("/", 1)[0]
    service = BlobServiceClient.from_connection_string(
        f"DefaultEndpointsProtocol=http;AccountName={ACCOUNT};"
        f"AccountKey={STORAGE_KEY};BlobEndpoint={root}/{ACCOUNT};"
    )
    container_name = unique("orders")
    container = service.create_container(container_name)
    try:
        payload = b'{"order":"local-example"}'
        container.upload_blob("incoming/order.json", payload, overwrite=True)
        assert container.download_blob("incoming/order.json").readall() == payload
    finally:
        service.delete_container(container_name)


def test_keyvault_secret_round_trip(
    keyvault_url: str, keyvault_ca_cert: str
) -> None:
    name = unique("order-key")
    with SecretClient(
        vault_url=keyvault_url,
        credential=LocalTokenCredential(),
        connection_verify=keyvault_ca_cert,
    ) as client:
        created = client.set_secret(name, "local-signing-key", tags={"env": "test"})
        assert client.get_secret(name).value == "local-signing-key"
        assert created.properties.tags == {"env": "test"}
        if created.properties.recovery_level != "Purgeable":
            client.begin_delete_secret(name).wait()
            client.purge_deleted_secret(name)


def test_cosmos_document_round_trip(cosmos_endpoint: str) -> None:
    database_name = unique("ordersdb")
    container_name = "orders"
    with CosmosClient(cosmos_endpoint, credential=COSMOS_KEY) as client:
        database = client.create_database(database_name)
        try:
            container = database.create_container(
                id=container_name, partition_key=PartitionKey(path="/tenant")
            )
            item = {
                "id": "order-1",
                "tenant": "north",
                "status": "queued",
                "total": 42,
            }
            container.upsert_item(item)
            fetched = container.read_item("order-1", partition_key="north")
            assert {key: fetched[key] for key in item} == item
            assert fetched["_etag"]

            query = "SELECT * FROM c WHERE c.tenant = @tenant AND c.status = @status"
            rows = list(
                container.query_items(
                    query=query,
                    parameters=[
                        {"name": "@tenant", "value": "north"},
                        {"name": "@status", "value": "queued"},
                    ],
                    enable_cross_partition_query=True,
                )
            )
            assert [row["id"] for row in rows] == ["order-1"]
        finally:
            client.delete_database(database_name)


def test_servicebus_send_receive_and_complete(
    servicebus_connection_string: str,
) -> None:
    queue = unique("orders")
    with ServiceBusClient.from_connection_string(
        servicebus_connection_string
    ) as client:
        with client.get_queue_sender(queue) as sender:
            sender.send_messages(ServiceBusMessage("order-created"))
        with client.get_queue_receiver(queue, max_wait_time=5) as receiver:
            messages = receiver.receive_messages(
                max_message_count=1, max_wait_time=5
            )
            assert len(messages) == 1
            assert str(messages[0]) == "order-created"
            receiver.complete_message(messages[0])
            assert receiver.receive_messages(max_message_count=1, max_wait_time=1) == []


def test_servicebus_uses_configured_lock_duration(
    servicebus_connection_string: str,
) -> None:
    """SERVICEBUS_LOCK_MS=1200 in emulator.conf controls redelivery timing."""
    queue = unique("lock-check")
    with ServiceBusClient.from_connection_string(
        servicebus_connection_string
    ) as client:
        with client.get_queue_sender(queue) as sender:
            sender.send_messages(ServiceBusMessage("expire-lock"))

        with client.get_queue_receiver(queue, max_wait_time=5) as first:
            received = first.receive_messages(max_message_count=1, max_wait_time=5)
            original = received[0]
            original_expiry = original.locked_until_utc
            assert original_expiry is not None
            assert original_expiry > datetime.now(timezone.utc)

            time.sleep(1.5)

            with client.get_queue_receiver(queue, max_wait_time=5) as second:
                redelivered = second.receive_messages(
                    max_message_count=1, max_wait_time=5
                )[0]
                assert str(redelivered) == "expire-lock"
                assert redelivered.delivery_count == 1
                assert redelivered.locked_until_utc > original_expiry
                second.complete_message(redelivered)

            with pytest.raises(MessageLockLostError):
                first.complete_message(original)

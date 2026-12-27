#!/usr/bin/env python3
"""Cross-service Azure SDK example for the local azure-emulator:local image.

Flow: store a signing secret in Key Vault, upload an order blob, enqueue a work
item, track status in Table Storage, store the order document in Cosmos DB, and
publish a Service Bus event. The worker consumes the queue item, verifies the
blob signature with the Key Vault secret, updates Table and Cosmos, and settles
the Service Bus event.

Only loopback endpoints and disposable fake credentials are used. State lives
in the emulator process and is cleared when the container stops.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import datetime, timezone

from azure.core.credentials import AccessToken, AzureNamedKeyCredential
from azure.data.tables import TableClient, TableServiceClient, UpdateMode
from azure.keyvault.secrets import SecretClient
from azure.servicebus import ServiceBusClient, ServiceBusMessage
from azure.storage.blob import BlobServiceClient, ContentSettings
from azure.storage.queue import QueueServiceClient

from azure.cosmos import CosmosClient, PartitionKey

ACCOUNT = "devstoreaccount1"
STORAGE_KEY = (
    "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/"
    "K1SZFPTOtr/KBHBeksoGMGw=="
)
COSMOS_KEY = (
    "C2y6yDjf5/R+ob0N8A7Cgv30VRDJIWEHLM+4QDU5DE2nQ9nDuVTqobD4b8mGGyPMbIZ"
    "nqyMsEcaGQy67XIw/Jw=="
)
SERVICEBUS_CONNECTION_STRING = os.getenv(
    "SERVICEBUS_CONNECTION_STRING",
    "Endpoint=sb://localhost:5672;"
    "SharedAccessKeyName=RootManageSharedAccessKey;"
    "SharedAccessKey=SAS_KEY_VALUE;"
    "UseDevelopmentEmulator=true;",
)


def env_url(name: str, default: str) -> str:
    return os.getenv(name, default).rstrip("/")


class LocalTokenCredential:
    """Offline TokenCredential accepted by the Key Vault emulator."""

    def get_token(self, *scopes, **kwargs) -> AccessToken:
        return AccessToken("emulator-token", int(time.time()) + 3600)


def sign(secret: str, payload: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def canonical_json(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def main() -> None:
    run_id = uuid.uuid4().hex[:8]
    order_id = f"ord-{run_id}"
    tenant = "north"
    container_name = f"orders-{run_id}"
    blob_name = f"incoming/{order_id}.json"
    queue_name = f"orders-{run_id}"
    table_name = f"orders{run_id}"
    cosmos_db_name = f"ordersdb-{run_id}"
    cosmos_container_name = "orders"
    secret_name = f"order-key-{run_id}"
    servicebus_queue = f"orders-sb-{run_id}"
    secret_value = f"local-signing-key-{run_id}"

    blob_endpoint = env_url(
        "BLOB_ENDPOINT", f"http://127.0.0.1:10000/{ACCOUNT}"
    )
    queue_endpoint = env_url(
        "QUEUE_ENDPOINT", f"http://127.0.0.1:10001/{ACCOUNT}"
    )
    table_endpoint = env_url(
        "TABLE_ENDPOINT", f"http://127.0.0.1:10002/{ACCOUNT}"
    )
    cosmos_endpoint = env_url("COSMOS_ENDPOINT", "http://127.0.0.1:8081")
    keyvault_url = env_url("KEYVAULT_URL", "https://127.0.0.1:8443").rstrip("/")
    keyvault_ca_cert = os.getenv("KEYVAULT_CA_CERT")
    if not keyvault_ca_cert:
        print(
            "WARNING: KEYVAULT_CA_CERT is not set; disabling local TLS "
            "verification for the Key Vault emulator."
        )

    blob_service = BlobServiceClient(blob_endpoint, credential=STORAGE_KEY)
    queue_service = QueueServiceClient(
        queue_endpoint,
        credential={"account_name": ACCOUNT, "account_key": STORAGE_KEY},
    )
    table_service = TableServiceClient(
        table_endpoint,
        credential=AzureNamedKeyCredential(ACCOUNT, STORAGE_KEY),
    )
    table_client = table_service.get_table_client(table_name)
    cosmos_client = CosmosClient(cosmos_endpoint, credential=COSMOS_KEY)
    keyvault_client = SecretClient(
        vault_url=keyvault_url,
        credential=LocalTokenCredential(),
        connection_verify=keyvault_ca_cert or False,
    )
    servicebus_client = ServiceBusClient.from_connection_string(
        SERVICEBUS_CONNECTION_STRING
    )

    blob_container = None
    queue_client = None
    cosmos_db = None
    table_created = False
    secret_created = False

    try:
        print(f"[python] run {run_id}: creating local resources")
        secret = keyvault_client.set_secret(
            secret_name, secret_value, tags={"run": run_id, "env": "examples"}
        )
        secret_created = True
        secret_version = secret.properties.version

        blob_container = blob_service.create_container(
            container_name, metadata={"run": run_id}
        )
        queue_client = queue_service.get_queue_client(queue_name)
        queue_client.create_queue(metadata={"run": run_id})
        table_client.create_table()
        table_created = True
        cosmos_db = cosmos_client.create_database_if_not_exists(id=cosmos_db_name)
        cosmos_container = cosmos_db.create_container_if_not_exists(
            id=cosmos_container_name, partition_key=PartitionKey(path="/tenant")
        )

        print("[python] producer: signing, uploading, enqueueing, storing")
        fetched_secret = keyvault_client.get_secret(secret_name)
        assert fetched_secret.value == secret_value

        order = {
            "id": order_id,
            "tenant": tenant,
            "amount": 42.5,
            "currency": "USD",
            "items": [{"sku": "book", "qty": 1}],
            "status": "created",
        }
        payload = canonical_json(order)
        signature = sign(fetched_secret.value, payload)

        blob_client = blob_container.get_blob_client(blob_name)
        blob_client.upload_blob(
            payload,
            overwrite=True,
            metadata={"orderid": order_id, "signature": signature},
            content_settings=ContentSettings(content_type="application/json"),
        )
        assert blob_client.get_blob_properties().metadata["signature"] == signature

        queue_client.send_message(
            json.dumps(
                {
                    "orderId": order_id,
                    "blobName": blob_name,
                    "signature": signature,
                }
            )
        )

        table_client.create_entity(
            {
                "PartitionKey": "order",
                "RowKey": order_id,
                "Status": "created",
                "Tenant": tenant,
                "Amount": 42.5,
                "BlobName": blob_name,
                "Signature": signature,
                "SecretVersion": secret_version,
            }
        )

        cosmos_container.upsert_item(
            {
                "id": order_id,
                "tenant": tenant,
                "status": "created",
                "amount": 42.5,
                "currency": "USD",
                "blobName": blob_name,
                "signature": signature,
                "secretVersion": secret_version,
                "items": order["items"],
            }
        )

        print("[python] worker: consuming queue and Service Bus events")
        received = queue_client.receive_message(visibility_timeout=30)
        assert received is not None, "queue message was not delivered"
        envelope = json.loads(received.content)
        assert envelope["orderId"] == order_id

        blob_bytes = blob_container.get_blob_client(
            envelope["blobName"]
        ).download_blob().readall()
        signing_secret = keyvault_client.get_secret(secret_name).value
        expected_signature = sign(signing_secret, blob_bytes)
        assert hmac.compare_digest(expected_signature, envelope["signature"]), (
            "blob signature did not match Key Vault signing key"
        )
        parsed_order = json.loads(blob_bytes.decode("utf-8"))
        assert parsed_order["id"] == order_id

        processed_at = datetime.now(timezone.utc).isoformat()
        table_client.upsert_entity(
            {
                "PartitionKey": "order",
                "RowKey": order_id,
                "Status": "processed",
                "ProcessedAt": datetime.now(timezone.utc),
            },
            mode=UpdateMode.MERGE,
        )
        cosmos_container.upsert_item(
            {
                "id": order_id,
                "tenant": tenant,
                "status": "processed",
                "amount": parsed_order["amount"],
                "currency": parsed_order["currency"],
                "blobName": blob_name,
                "signature": signature,
                "secretVersion": secret_version,
                "processedAt": processed_at,
                "items": parsed_order["items"],
            }
        )

        with servicebus_client.get_queue_sender(queue_name=servicebus_queue) as sender:
            sender.send_messages(
                ServiceBusMessage(
                    json.dumps(
                        {
                            "orderId": order_id,
                            "event": "OrderProcessed",
                            "tenant": tenant,
                        }
                    ),
                    message_id=order_id,
                    subject="OrderProcessed",
                    correlation_id=run_id,
                    application_properties={"orderId": order_id, "tenant": tenant},
                )
            )

        with servicebus_client.get_queue_receiver(
            queue_name=servicebus_queue, max_wait_time=10
        ) as receiver:
            messages = receiver.receive_messages(
                max_message_count=1, max_wait_time=10
            )
            assert len(messages) == 1, "Service Bus event was not received"
            event_message = messages[0]
            event_body = json.loads(str(event_message))
            assert event_body["event"] == "OrderProcessed"
            assert event_body["orderId"] == order_id
            assert event_message.subject == "OrderProcessed"
            receiver.complete_message(event_message)

        queue_client.delete_message(received)

        print("[python] verifying cross-service state and cleanup")
        downloaded = blob_container.get_blob_client(blob_name).download_blob().readall()
        assert downloaded == payload
        assert queue_client.receive_message() is None, "queue should be empty"

        table_entity = table_client.get_entity("order", order_id)
        assert table_entity["Status"] == "processed"
        assert table_entity["Signature"] == signature
        table_rows = list(
            table_client.query_entities(
                f"PartitionKey eq 'order' and RowKey eq '{order_id}'"
            )
        )
        assert len(table_rows) == 1 and table_rows[0]["Status"] == "processed"

        stored_doc = cosmos_container.read_item(item=order_id, partition_key=tenant)
        assert stored_doc["status"] == "processed"
        assert stored_doc["items"] == [{"sku": "book", "qty": 1}]
        query_rows = list(
            cosmos_container.query_items(
                query="SELECT * FROM c WHERE c.tenant = @tenant AND c.status = @status",
                parameters=[
                    {"name": "@tenant", "value": tenant},
                    {"name": "@status", "value": "processed"},
                ],
                enable_cross_partition_query=True,
            )
        )
        assert len(query_rows) == 1 and query_rows[0]["id"] == order_id

        final_secret = keyvault_client.get_secret(secret_name)
        assert final_secret.value == secret_value
        assert final_secret.properties.version == secret_version

        print(
            f"[python] OK order={order_id} blob={blob_name} "
            f"table={table_name} cosmos={cosmos_db_name} sb={servicebus_queue}"
        )
    finally:
        print("[python] cleanup: deleting local resources")
        cleanup_errors: list[str] = []
        if blob_container is not None:
            try:
                blob_container.delete_container()
            except Exception as exc:  # pragma: no cover - best-effort cleanup
                cleanup_errors.append(f"blob container: {exc}")
        if queue_client is not None:
            try:
                queue_client.delete_queue()
            except Exception as exc:
                cleanup_errors.append(f"queue: {exc}")
        if table_created:
            try:
                table_client.delete_table()
            except Exception as exc:
                cleanup_errors.append(f"table: {exc}")
        if cosmos_db is not None:
            try:
                cosmos_client.delete_database(cosmos_db_name)
            except Exception as exc:
                cleanup_errors.append(f"cosmos database: {exc}")
        if secret_created:
            try:
                poller = keyvault_client.begin_delete_secret(secret_name)
                poller.result()
                keyvault_client.purge_deleted_secret(secret_name)
            except Exception as exc:
                cleanup_errors.append(f"key vault secret: {exc}")
        try:
            servicebus_client.close()
        except Exception:
            pass
        keyvault_client.close()
        cosmos_client.close()
        if cleanup_errors:
            print("[python] cleanup warnings:")
            for error in cleanup_errors:
                print(f"  - {error}")
        else:
            print("[python] cleanup complete")


if __name__ == "__main__":
    main()

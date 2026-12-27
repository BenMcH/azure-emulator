"""Exercise a partitioned document lookup using a Storage Queue message."""
import base64
import json
import os
from uuid import uuid4

import pytest
from azure.cosmos import CosmosClient, PartitionKey
from azure.storage.queue import QueueClient


@pytest.mark.skipif(
    not {"TEST_COSMOS_PORT", "TEST_QUEUES_PORT"} <= os.environ.keys(),
    reason="requires Cosmos and Queue Storage in the same run",
)
def test_queued_document_reference_resolves_within_partition():
    name = f"orders-{uuid4().hex}"
    key = base64.b64encode(b"local-integration-test-key").decode()
    endpoint = f"http://127.0.0.1:{os.environ['TEST_COSMOS_PORT']}"
    account = f"http://127.0.0.1:{os.environ['TEST_QUEUES_PORT']}/devstoreaccount1"
    with CosmosClient(endpoint, credential=key, enable_endpoint_discovery=False) as cosmos, QueueClient(
        account, name, credential=key
    ) as queue:
        database = cosmos.create_database(id=name)
        try:
            orders = database.create_container(id="orders", partition_key=PartitionKey(path="/tenant"))
            queue.create_queue()
            try:
                for tenant, amount in [("north", 17), ("south", 29)]:
                    orders.create_item({"id": "42", "tenant": tenant, "amount": amount})
                queue.send_message(json.dumps({"tenant": "north", "id": "42"}))
                message = queue.receive_message()
                reference = json.loads(message.content)
                order = orders.read_item(item=reference["id"], partition_key=reference["tenant"])
                assert order["amount"] == 17
                queue.delete_message(message)
            finally:
                queue.delete_queue()
        finally:
            cosmos.delete_database(database)

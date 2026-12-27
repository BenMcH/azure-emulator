import os
import socket
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceNotFoundError,
)
from azure.storage.queue import QueueServiceClient

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT_KEY = (
    "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/"
    "K1SZFPTOtr/KBHBeksoGMGw=="
)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_port(port: int, proc: subprocess.Popen, log_path: Path) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"queues server exited early:\n{log_path.read_text()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"queues server did not listen on port {port}\n{log_path.read_text()}")


@pytest.fixture(scope="session")
def queues_base_url(tmp_path_factory):
    if port := os.getenv("TEST_QUEUES_PORT"):
        yield f"http://127.0.0.1:{int(port)}"
        return
    port = free_port()
    log_path = tmp_path_factory.mktemp("queues") / "server.log"
    env = os.environ.copy()
    env["QUEUES_HOST"] = "127.0.0.1"
    env["QUEUES_PORT"] = str(port)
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


def service_for(base_url: str, account: str = "devstoreaccount1") -> QueueServiceClient:
    return QueueServiceClient(
        f"{base_url}/{account}",
        credential={"account_name": account, "account_key": ACCOUNT_KEY},
    )


@pytest.fixture(scope="session")
def service(queues_base_url):
    return service_for(queues_base_url)


@pytest.fixture
def queue_name() -> str:
    return "q-" + uuid.uuid4().hex[:12]


def new_queue(service: QueueServiceClient, name: str, metadata=None):
    client = service.get_queue_client(name)
    client.create_queue(metadata=metadata)
    return client


def error_code(exc: HttpResponseError) -> str:
    code = getattr(exc, "error_code", None)
    return getattr(code, "value", str(code))


def test_queue_crud_listing_metadata_and_isolation(queues_base_url, service, queue_name):
    client = new_queue(service, queue_name, metadata={"Owner": "Alice", "env": "test"})
    props = client.get_queue_properties()
    assert props.metadata == {"Owner": "Alice", "env": "test"}
    assert props.approximate_message_count == 0

    with pytest.raises(ResourceExistsError):
        client.create_queue()

    with pytest.raises(HttpResponseError) as bad_name:
        service.create_queue("Bad_Name")
    assert bad_name.value.status_code == 400
    assert error_code(bad_name.value) == "InvalidResourceName"

    names = sorted(f"{queue_name}-{suffix}" for suffix in ("alpha", "beta", "gamma"))
    for index, name in enumerate(names):
        new_queue(service, name, metadata={"index": str(index)})

    listed = list(service.list_queues(name_starts_with=f"{queue_name}-", include_metadata=True))
    assert [item.name for item in listed] == names
    assert [item.metadata for item in listed] == [
        {"index": "0"},
        {"index": "1"},
        {"index": "2"},
    ]

    paged = list(
        service.list_queues(
            name_starts_with=f"{queue_name}-",
            include_metadata=True,
            results_per_page=2,
        )
    )
    assert [item.name for item in paged] == names
    assert [item.metadata for item in paged] == [
        {"index": "0"},
        {"index": "1"},
        {"index": "2"},
    ]

    plain = list(service.list_queues(name_starts_with=f"{queue_name}-"))
    assert [item.name for item in plain] == names
    assert all(item.metadata is None for item in plain)
    assert list(service.list_queues(name_starts_with=f"{queue_name}-missing")) == []

    client.set_queue_metadata({"NewKey": "new-value"})
    assert client.get_queue_properties().metadata == {"NewKey": "new-value"}
    client.set_queue_metadata({})
    assert client.get_queue_properties().metadata == {}

    other = service_for(queues_base_url, "secondacct")
    other_client = new_queue(other, queue_name, metadata={"account": "two"})
    assert other_client.get_queue_properties().metadata == {"account": "two"}
    assert service.get_queue_client(queue_name).get_queue_properties().metadata == {}

    other_client.delete_queue()
    with pytest.raises(ResourceNotFoundError):
        other_client.get_queue_properties()
    with pytest.raises(ResourceNotFoundError) as missing:
        other_client.delete_queue()
    assert error_code(missing.value) == "QueueNotFound"
    # Deleting the queue in the second account left the first account's queue intact.
    assert client.get_queue_properties().metadata == {}


def test_account_isolation_with_messages(queues_base_url, queue_name):
    account_a = service_for(queues_base_url, "acct-a")
    account_b = service_for(queues_base_url, "acct-b")
    qa = new_queue(account_a, queue_name, metadata={"account": "a"})
    qb = new_queue(account_b, queue_name, metadata={"account": "b"})

    qa.send_message("message-a")
    qb.send_message("message-b")
    assert qa.receive_message().content == "message-a"
    assert qb.receive_message().content == "message-b"
    assert qa.peek_messages() == []

    qa.delete_queue()
    assert qb.get_queue_properties().metadata == {"account": "b"}


def test_message_roundtrip_peek_receive_update_delete(service, queue_name):
    client = new_queue(service, queue_name)
    content = 'line 1\nline 2\r\n"quoted" & <tag> \\ slash ü 日本語 😀'
    sent = client.send_message(content, time_to_live=300)
    assert sent.id
    assert sent.content == content
    assert sent.inserted_on.tzinfo is not None
    assert sent.inserted_on.utcoffset() == timezone.utc.utcoffset(sent.inserted_on)
    assert sent.expires_on > sent.inserted_on
    assert sent.pop_receipt
    assert sent.next_visible_on is not None

    peeked = client.peek_messages(max_messages=10)
    assert len(peeked) == 1
    assert peeked[0].id == sent.id
    assert peeked[0].content == content
    assert peeked[0].dequeue_count == 0
    assert peeked[0].inserted_on == sent.inserted_on
    assert peeked[0].expires_on == sent.expires_on
    assert peeked[0].pop_receipt is None
    assert peeked[0].next_visible_on is None

    received = client.receive_message(visibility_timeout=30)
    assert received.id == sent.id
    assert received.content == content
    assert received.dequeue_count == 1
    assert received.pop_receipt and received.pop_receipt != sent.pop_receipt
    assert received.next_visible_on is not None

    assert client.peek_messages() == []
    assert client.receive_message() is None

    updated = client.update_message(received, content="updated content", visibility_timeout=0)
    assert updated.id == received.id
    assert updated.content == "updated content"
    assert updated.pop_receipt != received.pop_receipt
    assert updated.next_visible_on is not None

    peeked_updated = client.peek_messages(max_messages=1)
    assert len(peeked_updated) == 1
    assert peeked_updated[0].content == "updated content"
    assert peeked_updated[0].dequeue_count == 1

    with pytest.raises(HttpResponseError) as stale_update:
        client.update_message(received, content="stale")
    assert stale_update.value.status_code == 400
    assert error_code(stale_update.value) == "PopReceiptMismatch"
    with pytest.raises(HttpResponseError) as stale_delete:
        client.delete_message(received)
    assert stale_delete.value.status_code == 400
    assert error_code(stale_delete.value) == "PopReceiptMismatch"

    received_again = client.receive_message(visibility_timeout=30)
    assert received_again.id == sent.id
    assert received_again.content == "updated content"
    assert received_again.dequeue_count == 2
    assert received_again.pop_receipt != updated.pop_receipt

    client.delete_message(received_again)
    assert client.peek_messages() == []
    with pytest.raises(ResourceNotFoundError) as gone:
        client.delete_message(received_again)
    assert error_code(gone.value) == "MessageNotFound"


def test_visibility_timeout_expiry_dequeue_count_and_receipts(service, queue_name):
    client = new_queue(service, queue_name)
    client.send_message("visible-after-timeout")

    first = client.receive_message(visibility_timeout=1)
    assert first is not None
    assert first.dequeue_count == 1
    first_receipt = first.pop_receipt

    assert client.receive_message(visibility_timeout=30) is None
    assert client.peek_messages() == []

    time.sleep(1.2)
    assert client.peek_messages()[0].dequeue_count == 1
    second = client.receive_message(visibility_timeout=30)
    assert second is not None
    assert second.dequeue_count == 2
    assert second.pop_receipt != first_receipt

    with pytest.raises(HttpResponseError) as stale_delete:
        client.delete_message(first.id, pop_receipt=first_receipt)
    assert error_code(stale_delete.value) == "PopReceiptMismatch"
    with pytest.raises(HttpResponseError) as stale_update:
        client.update_message(first.id, pop_receipt=first_receipt, visibility_timeout=0)
    assert error_code(stale_update.value) == "PopReceiptMismatch"

    client.delete_message(second)


def test_send_visibility_ttl_expiry_and_infinite_ttl(service, queue_name):
    client = new_queue(service, queue_name)
    delayed = client.send_message("delayed", visibility_timeout=1)
    assert delayed.next_visible_on > delayed.inserted_on
    assert client.receive_message() is None
    assert client.peek_messages() == []
    time.sleep(1.2)
    received = client.receive_message()
    assert received is not None and received.content == "delayed"
    assert received.dequeue_count == 1
    client.delete_message(received)

    client.send_message("expiring", time_to_live=1)
    assert len(client.peek_messages()) == 1
    assert client.get_queue_properties().approximate_message_count == 1
    time.sleep(1.2)
    assert client.peek_messages() == []
    assert client.receive_message() is None
    assert client.get_queue_properties().approximate_message_count == 0

    forever = client.send_message("forever", time_to_live=-1)
    assert forever.expires_on.year == 9999
    peeked = client.peek_messages()
    assert len(peeked) == 1
    assert peeked[0].expires_on.year == 9999
    client.clear_messages()


def test_multiple_messages_fifo_pagination_clear_and_counts(service, queue_name):
    client = new_queue(service, queue_name)
    for index in range(5):
        client.send_message(f"message-{index}")

    assert client.get_queue_properties().approximate_message_count == 5
    peeked = client.peek_messages(max_messages=10)
    assert [message.content for message in peeked] == [f"message-{index}" for index in range(5)]
    assert all(message.dequeue_count == 0 for message in peeked)

    received = list(client.receive_messages(messages_per_page=2, visibility_timeout=30))
    assert [message.content for message in received] == [f"message-{index}" for index in range(5)]
    assert all(message.dequeue_count == 1 for message in received)
    assert client.receive_message() is None
    # Invisible messages still count toward the queue's approximate count.
    assert client.get_queue_properties().approximate_message_count == 5
    client.delete_message(received[0])
    assert client.get_queue_properties().approximate_message_count == 4

    client.clear_messages()
    assert client.peek_messages() == []
    assert client.get_queue_properties().approximate_message_count == 0
    client.send_message("after-clear")
    assert [message.content for message in client.peek_messages()] == ["after-clear"]


def test_update_visibility_only_preserves_content(service, queue_name):
    client = new_queue(service, queue_name)
    sent = client.send_message("keep-me")
    first = client.receive_message(visibility_timeout=30)
    assert first is not None
    updated = client.update_message(first, visibility_timeout=0)
    assert updated.pop_receipt != first.pop_receipt
    peeked = client.peek_messages()
    assert len(peeked) == 1
    assert peeked[0].content == "keep-me"
    second = client.receive_message(visibility_timeout=30)
    assert second is not None
    assert second.content == "keep-me"
    assert second.dequeue_count == 2
    assert second.pop_receipt != updated.pop_receipt
    client.delete_message(second)


def test_large_and_empty_message_roundtrip(service, queue_name):
    client = new_queue(service, queue_name)
    large = "0123456789abcdef" * 3750  # 60,000 bytes
    client.send_message(large)
    peeked = client.peek_messages()
    assert len(peeked) == 1
    assert peeked[0].content == large
    received = client.receive_message(visibility_timeout=30)
    assert received is not None
    assert received.content == large
    client.delete_message(received)

    client.send_message("")
    empty = client.receive_message(visibility_timeout=30)
    assert empty is not None
    assert empty.content == ""
    client.delete_message(empty)


def test_errors_for_missing_resources_and_bad_requests(queues_base_url, service, queue_name):
    missing = service.get_queue_client("missing-" + queue_name)
    with pytest.raises(ResourceNotFoundError) as exc:
        missing.receive_message()
    assert exc.value.status_code == 404
    assert error_code(exc.value) == "QueueNotFound"
    with pytest.raises(ResourceNotFoundError):
        missing.send_message("x")
    with pytest.raises(ResourceNotFoundError):
        missing.get_queue_properties()
    with pytest.raises(ResourceNotFoundError):
        missing.delete_queue()

    client = new_queue(service, queue_name)
    with pytest.raises(HttpResponseError) as too_large:
        client.send_message("x" * 65537)
    assert too_large.value.status_code == 400
    assert error_code(too_large.value) == "MessageTooLarge"

    with pytest.raises(HttpResponseError) as bad_vt:
        client.send_message("x", visibility_timeout=604801)
    assert bad_vt.value.status_code == 400
    with pytest.raises(HttpResponseError) as bad_receive_vt:
        client.receive_message(visibility_timeout=0)
    assert bad_receive_vt.value.status_code == 400
    with pytest.raises(HttpResponseError) as bad_ttl:
        client.send_message("x", time_to_live=0)
    assert bad_ttl.value.status_code == 400

    with pytest.raises(ResourceNotFoundError) as no_message:
        client.update_message(
            "does-not-exist", pop_receipt="pr-1", content="x", visibility_timeout=0
        )
    assert error_code(no_message.value) == "MessageNotFound"
    with pytest.raises(ResourceNotFoundError) as no_delete:
        client.delete_message("does-not-exist", pop_receipt="pr-1")
    assert error_code(no_delete.value) == "MessageNotFound"

    account_url = f"{queues_base_url}/devstoreaccount1/{queue_name}/messages"
    malformed = requests.post(account_url, data="<QueueMessage>", timeout=5)
    assert malformed.status_code == 400
    assert malformed.headers.get("x-ms-error-code") == "InvalidXmlDocument"

    bad_count = requests.get(
        account_url, params={"numofmessages": "33"}, timeout=5
    )
    assert bad_count.status_code == 400
    assert bad_count.headers.get("x-ms-error-code") == "OutOfRangeQueryParameterValue"

    missing_receipt = requests.delete(
        f"{account_url}/message-id", timeout=5
    )
    assert missing_receipt.status_code == 400
    assert missing_receipt.headers.get("x-ms-error-code") == "MissingRequiredQueryParameter"

    wrong_method = requests.put(account_url, timeout=5)
    assert wrong_method.status_code == 405
    assert wrong_method.headers.get("x-ms-error-code") == "UnsupportedHttpVerb"

    unknown = requests.get(f"{queues_base_url}/devstoreaccount1/not/a/route", timeout=5)
    assert unknown.status_code == 404


def test_connection_string_development_storage_default_port():
    # The emulator defaults to Azurite's path-style queue port and account name.
    # This only checks the documented defaults without requiring port 10001 to be free.
    src = (ROOT / "server.blood").read_text()
    assert 'DEFAULT_PORT: u64 = 10001' in src
    assert 'DEFAULT_HOST: str = "127.0.0.1"' in src


def test_cli_host_port_binding(tmp_path):
    port = free_port()
    log_path = tmp_path / "cli-server.log"
    log = log_path.open("wb")
    proc = subprocess.Popen(
        ["bash", str(ROOT / "run.sh"), "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        env={k: v for k, v in os.environ.items() if k not in ("QUEUES_HOST", "QUEUES_PORT")},
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        wait_for_port(port, proc, log_path)
        svc = service_for(f"http://127.0.0.1:{port}", "cliacct")
        qc = new_queue(svc, "cli-queue", metadata={"source": "cli"})
        qc.send_message("hello")
        assert qc.peek_messages()[0].content == "hello"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        log.close()

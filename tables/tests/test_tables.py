import json
import math
import os
import socket
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests
from azure.core import MatchConditions
from azure.core.credentials import AzureNamedKeyCredential
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
)
from azure.data.tables import (
    EdmType,
    EntityProperty,
    TableClient,
    TableServiceClient,
    TableTransactionError,
    UpdateMode,
)


ROOT = Path(__file__).resolve().parents[1]
ACCOUNT_KEY = "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_port(port: int, proc: subprocess.Popen, log_path: Path) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"tables server exited early:\n{log_path.read_text()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"tables server did not listen on port {port}\n{log_path.read_text()}")


class Service:
    def __init__(self, port: int):
        self.port = port
        self.credential = AzureNamedKeyCredential("devstoreaccount1", ACCOUNT_KEY)

    def base(self, account: str = "devstoreaccount1") -> str:
        return f"http://127.0.0.1:{self.port}/{account}"

    def endpoint(self, account: str = "devstoreaccount1") -> str:
        return self.base(account)

    def service(self, account: str = "devstoreaccount1") -> TableServiceClient:
        return TableServiceClient(self.endpoint(account), credential=self.credential)

    def table(self, name: str, account: str = "devstoreaccount1") -> TableClient:
        return TableClient(self.endpoint(account), name, credential=self.credential)

    def make_table(self, prefix: str = "tbl", account: str = "devstoreaccount1") -> tuple[TableClient, str]:
        name = f"{prefix}{uuid.uuid4().hex[:8]}"
        client = self.table(name, account)
        client.create_table()
        return client, name


@pytest.fixture(scope="session")
def service(tmp_path_factory):
    if port := os.getenv("TEST_TABLES_PORT"):
        yield Service(int(port))
        return
    port = free_port()
    log_path = tmp_path_factory.mktemp("tables") / "server.log"
    env = os.environ.copy()
    env["TABLES_PORT"] = str(port)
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
        yield Service(port)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        log.close()


@pytest.fixture
def account() -> str:
    return "acct" + uuid.uuid4().hex[:12]


@pytest.fixture
def table(service, account):
    client, name = service.make_table("tbl", account)
    return client


def test_table_crud_and_isolation(service, account):
    svc = service.service(account)
    name = "tbl" + uuid.uuid4().hex[:8]
    client = svc.create_table(name)
    assert client.table_name == name
    assert name in [t.name for t in svc.list_tables()]
    with pytest.raises(ResourceExistsError):
        svc.create_table(name)

    # Same table name can exist in another account with independent data.
    other_account = "other" + uuid.uuid4().hex[:10]
    other = service.table(name, other_account)
    other.create_table()
    client.create_entity({"PartitionKey": "p", "RowKey": "r", "owner": "first"})
    other.create_entity({"PartitionKey": "p", "RowKey": "r", "owner": "second"})
    assert client.get_entity("p", "r")["owner"] == "first"
    assert other.get_entity("p", "r")["owner"] == "second"
    assert [t.name for t in service.service(other_account).list_tables()] == [name]

    # Deleting from one account leaves the other account untouched.
    client.delete_table()
    with pytest.raises(ResourceNotFoundError):
        client.get_entity("p", "r")
    other.delete_table()
    assert [t.name for t in service.service(other_account).list_tables()] == []


def test_table_query_and_pagination(service, account):
    svc = service.service(account)
    prefix = "pg" + uuid.uuid4().hex[:6]
    names = [f"{prefix}{i:02d}" for i in range(5)]
    for name in names:
        svc.create_table(name)
    svc.create_table("unrelated" + uuid.uuid4().hex[:6])

    found = list(svc.query_tables(f"TableName ge '{prefix}' and TableName le '{prefix}99'"))
    assert [t.name for t in found] == names
    # Page size smaller than the result set exercises table continuation tokens.
    paged = list(
        svc.query_tables(
            f"TableName ge '{prefix}' and TableName le '{prefix}99'",
            results_per_page=2,
        )
    )
    assert [t.name for t in paged] == names

    for name in names:
        svc.delete_table(name)
        # Deleting a missing table is a no-op through the SDK.
        svc.delete_table(name)
    assert list(svc.query_tables(f"TableName ge '{prefix}' and TableName le '{prefix}99'")) == []


def test_entity_typed_roundtrip_and_unicode(service, table):
    when = datetime(2024, 5, 6, 7, 8, 9, 123456, tzinfo=timezone.utc)
    guid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    entity = {
        "PartitionKey": "p ü 1",
        "RowKey": "r 'quote' / é",
        "string": 'line1\nline2\t"quoted" \\ ü 日本語 😀',
        "int32": 42,
        "negative": -2147483648,
        "int64": (9223372036854775807, EdmType.INT64),
        "boolean": True,
        "double": 3.141592653589793,
        "infinite": float("inf"),
        "nan": float("nan"),
        "datetime": when,
        "guid": guid,
        "binary": b"\x00\x01\x02hello\xff",
        "explicit_string": EntityProperty("explicit", EdmType.STRING),
    }
    created = table.create_entity(entity)
    assert created["etag"].startswith('W/"datetime')

    got = table.get_entity(entity["PartitionKey"], entity["RowKey"])
    assert got["PartitionKey"] == entity["PartitionKey"]
    assert got["RowKey"] == entity["RowKey"]
    assert got["string"] == entity["string"]
    assert got["int32"] == 42
    assert got["negative"] == -2147483648
    assert isinstance(got["int64"], EntityProperty)
    assert got["int64"].value == 9223372036854775807
    assert got["int64"].edm_type == EdmType.INT64
    assert got["boolean"] is True
    assert got["double"] == 3.141592653589793
    assert math.isinf(got["infinite"]) and got["infinite"] > 0
    assert math.isnan(got["nan"])
    assert got["datetime"] == when
    assert got["datetime"].utcoffset() == timezone.utc.utcoffset(when)
    assert got["guid"] == guid
    assert got["binary"] == b"\x00\x01\x02hello\xff"
    assert got["explicit_string"] == "explicit"
    assert got.metadata["etag"] == created["etag"]
    assert got.metadata["timestamp"] is not None

    # Keys with spaces, quotes, slashes and unicode survive update and delete.
    table.update_entity(
        {"PartitionKey": entity["PartitionKey"], "RowKey": entity["RowKey"], "extra": 1},
        mode=UpdateMode.MERGE,
    )
    assert table.get_entity(entity["PartitionKey"], entity["RowKey"])["extra"] == 1
    table.delete_entity(entity["PartitionKey"], entity["RowKey"])
    with pytest.raises(ResourceNotFoundError):
        table.get_entity(entity["PartitionKey"], entity["RowKey"])


def test_merge_replace_upsert_and_etag_conditions(service, table):
    pk = "p"
    first = table.create_entity(
        {
            "PartitionKey": pk,
            "RowKey": "r",
            "a": 1,
            "b": "two",
            "c": True,
        }
    )
    assert first["etag"]

    merged = table.update_entity(
        {"PartitionKey": pk, "RowKey": "r", "b": "merged", "d": 4},
        mode=UpdateMode.MERGE,
    )
    assert merged["etag"] != first["etag"]
    got = table.get_entity(pk, "r")
    assert got["a"] == 1 and got["b"] == "merged" and got["c"] is True and got["d"] == 4

    replaced = table.update_entity(
        {"PartitionKey": pk, "RowKey": "r", "only": "new"},
        mode=UpdateMode.REPLACE,
    )
    assert replaced["etag"] != merged["etag"]
    got = table.get_entity(pk, "r")
    assert got["only"] == "new"
    assert "a" not in got and "b" not in got and "d" not in got

    # Upsert merge creates a missing entity, then merges into an existing one.
    created = table.upsert_entity({"PartitionKey": pk, "RowKey": "new", "x": 1}, mode=UpdateMode.MERGE)
    assert created["etag"]
    table.upsert_entity({"PartitionKey": pk, "RowKey": "new", "y": 2}, mode=UpdateMode.MERGE)
    assert table.get_entity(pk, "new")["x"] == 1
    assert table.get_entity(pk, "new")["y"] == 2
    # Upsert replace replaces an existing entity and can create too.
    table.upsert_entity({"PartitionKey": pk, "RowKey": "new", "z": 3}, mode=UpdateMode.REPLACE)
    got = table.get_entity(pk, "new")
    assert got["z"] == 3 and "x" not in got and "y" not in got
    table.upsert_entity({"PartitionKey": pk, "RowKey": "created", "k": 1}, mode=UpdateMode.REPLACE)
    assert table.get_entity(pk, "created")["k"] == 1

    # Conditional update with matching and stale ETags.
    current = table.get_entity(pk, "new")
    updated = table.update_entity(
        {"PartitionKey": pk, "RowKey": "new", "z": 4},
        mode=UpdateMode.MERGE,
        etag=current.metadata["etag"],
        match_condition=MatchConditions.IfNotModified,
    )
    assert updated["etag"] != current.metadata["etag"]
    with pytest.raises(ResourceModifiedError):
        table.update_entity(
            {"PartitionKey": pk, "RowKey": "new", "z": 5},
            mode=UpdateMode.MERGE,
            etag=current.metadata["etag"],
            match_condition=MatchConditions.IfNotModified,
        )
    with pytest.raises(ResourceModifiedError):
        table.delete_entity(
            pk,
            "new",
            etag=current.metadata["etag"],
            match_condition=MatchConditions.IfNotModified,
        )
    assert table.get_entity(pk, "new")["z"] == 4

    with pytest.raises(ResourceNotFoundError):
        table.update_entity({"PartitionKey": pk, "RowKey": "missing", "a": 1}, mode=UpdateMode.MERGE)
    assert table.delete_entity(pk, "missing") is None

    deleted_etag = table.get_entity(pk, "new").metadata["etag"]
    table.delete_entity(pk, "new", etag=deleted_etag, match_condition=MatchConditions.IfNotModified)
    with pytest.raises(ResourceNotFoundError):
        table.get_entity(pk, "new")


def test_filters_typed_and_functions(service, table):
    when = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    guid = uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    rows = [
        {"PartitionKey": "a", "RowKey": "01", "name": "O'Brien", "n": 1, "score": 1.5, "ok": True, "when": when, "big": (2**40, EdmType.INT64), "gid": guid, "raw": b"\x00\x01"},
        {"PartitionKey": "a", "RowKey": "02", "name": "Alice", "n": 5, "score": 4.5, "ok": False, "when": datetime(2024, 2, 1, tzinfo=timezone.utc), "big": (2**40 + 1, EdmType.INT64), "gid": uuid.UUID("11111111-2222-3333-4444-555555555555"), "raw": b"\x02"},
        {"PartitionKey": "b", "RowKey": "03", "name": "Bob", "n": 10, "score": 10.0, "ok": True, "when": datetime(2024, 3, 1, tzinfo=timezone.utc), "big": (5, EdmType.INT64), "gid": guid, "raw": b"\x00\x01"},
    ]
    for row in rows:
        table.create_entity(row)

    def keys(filter_expr, **kwargs):
        return [(e["PartitionKey"], e["RowKey"]) for e in table.query_entities(filter_expr, **kwargs)]

    assert keys("PartitionKey eq 'a'") == [("a", "01"), ("a", "02")]
    assert keys("PartitionKey eq 'a' and RowKey gt '01'") == [("a", "02")]
    assert keys("name eq 'O''Brien'") == [("a", "01")]
    assert keys("n ge 5 and n lt 10") == [("a", "02")]
    assert keys("score gt 2.0") == [("a", "02"), ("b", "03")]
    assert keys("ok eq true or n eq 10") == [("a", "01"), ("b", "03")]
    assert keys("not (PartitionKey eq 'a')") == [("b", "03")]
    assert keys("PartitionKey eq 'a' and (n eq 1 or n eq 10)") == [("a", "01")]
    assert keys("name eq @name and n ge @min", parameters={"name": "Alice", "min": 5}) == [("a", "02")]
    assert keys("when ge @when", parameters={"when": when}) == [("a", "01"), ("a", "02"), ("b", "03")]
    assert keys("big eq @big", parameters={"big": 2**40}) == [("a", "01")]
    assert keys("gid eq @gid", parameters={"gid": guid}) == [("a", "01"), ("b", "03")]
    assert keys("raw eq @raw", parameters={"raw": b"\x00\x01"}) == [("a", "01"), ("b", "03")]
    assert keys("startswith(name, 'A')") == [("a", "02")]
    assert keys("endswith(name, 'b')") == [("b", "03")]
    assert keys("substringof('li', name)") == [("a", "02")]
    assert keys("length(name) eq 3") == [("b", "03")]
    assert keys("tolower(name) eq 'alice'") == [("a", "02")]
    assert keys("missing eq null") == [("a", "01"), ("a", "02"), ("b", "03")]
    assert keys("missing ne null") == []

    # Projection only returns requested properties (plus metadata etag).
    projected = list(table.query_entities("PartitionKey eq 'a' and RowKey eq '02'", select=["name", "n"]))
    assert len(projected) == 1
    ent = projected[0]
    assert ent["name"] == "Alice" and ent["n"] == 5
    assert "PartitionKey" not in ent and "RowKey" not in ent and "score" not in ent
    assert ent.metadata["etag"]
    only = table.get_entity("a", "02", select=["name"])
    assert only["name"] == "Alice" and "n" not in only and "PartitionKey" not in only

    with pytest.raises(HttpResponseError) as exc:
        list(table.query_entities("PartitionKey eq 'a' and ("))
    assert exc.value.status_code == 400


def test_entity_pagination_and_continuation(service, account, table):
    created = []
    for pk in ["p 2", "p 1"]:
        for rk in ["r 03", "r 01", "r 02"]:
            item = {"PartitionKey": pk, "RowKey": rk, "value": f"{pk}/{rk}"}
            table.create_entity(item)
            created.append((pk, rk))
    expected = sorted(created)

    got = list(table.list_entities(results_per_page=2))
    assert [(e["PartitionKey"], e["RowKey"]) for e in got] == expected
    filtered = list(
        table.query_entities(
            "PartitionKey eq 'p 1'",
            results_per_page=1,
        )
    )
    assert [(e["PartitionKey"], e["RowKey"]) for e in filtered] == [
        ("p 1", "r 01"),
        ("p 1", "r 02"),
        ("p 1", "r 03"),
    ]

    # Raw pagination verifies $top and continuation headers.
    url = f"{service.base(account)}/{table.table_name}()"
    params = {"$top": 2}
    seen = []
    pages = 0
    while True:
        response = requests.get(url, params=params, timeout=5)
        assert response.status_code == 200, response.text
        body = response.json()
        for ent in body["value"]:
            seen.append((ent["PartitionKey"], ent["RowKey"]))
        pages += 1
        next_pk = response.headers.get("x-ms-continuation-NextPartitionKey")
        next_rk = response.headers.get("x-ms-continuation-NextRowKey")
        if not next_pk and not next_rk:
            break
        params = {"$top": 2, "NextPartitionKey": next_pk, "NextRowKey": next_rk}
        assert pages < 10
    assert seen == expected
    assert pages == 3


def test_batch_transactions_atomic(service, table):
    pk = "batch"
    result = table.submit_transaction(
        [
            ("create", {"PartitionKey": pk, "RowKey": "1", "v": 1}),
            ("create", {"PartitionKey": pk, "RowKey": "2", "v": 2}),
            ("upsert", {"PartitionKey": pk, "RowKey": "3", "v": 3}),
            ("upsert", {"PartitionKey": pk, "RowKey": "2", "v": 20}, {"mode": UpdateMode.MERGE}),
        ]
    )
    assert len(result) == 4
    assert all(item["etag"] for item in result)
    assert len({item["etag"] for item in result}) == 4
    # Every write has a unique ETag:
    entities = {e["RowKey"]: dict(e) for e in table.query_entities("PartitionKey eq 'batch'")}
    assert entities["1"]["v"] == 1
    assert entities["2"]["v"] == 20
    assert entities["3"]["v"] == 3

    # Transaction failure rolls back earlier operations and reports the index.
    with pytest.raises(TableTransactionError) as exc:
        table.submit_transaction(
            [
                ("create", {"PartitionKey": pk, "RowKey": "4", "v": 4}),
                ("upsert", {"PartitionKey": pk, "RowKey": "5", "v": 5}),
                ("create", {"PartitionKey": pk, "RowKey": "1", "v": 99}),
            ]
        )
    assert exc.value.status_code == 409
    assert exc.value.index == 2
    current = {e["RowKey"] for e in table.query_entities("PartitionKey eq 'batch'")}
    assert current == {"1", "2", "3"}

    # Update and delete in a batch, with a stale ETag causing a full rollback.
    first_etag = table.get_entity(pk, "1").metadata["etag"]
    table.submit_transaction(
        [
            ("update", {"PartitionKey": pk, "RowKey": "1", "v": 11}, {"mode": UpdateMode.MERGE, "etag": first_etag, "match_condition": MatchConditions.IfNotModified}),
            ("delete", {"PartitionKey": pk, "RowKey": "3"}),
        ]
    )
    assert table.get_entity(pk, "1")["v"] == 11
    with pytest.raises(ResourceNotFoundError):
        table.get_entity(pk, "3")
    stale = first_etag
    with pytest.raises(TableTransactionError) as exc:
        table.submit_transaction(
            [
                ("create", {"PartitionKey": pk, "RowKey": "6", "v": 6}),
                ("update", {"PartitionKey": pk, "RowKey": "1", "v": 12}, {"mode": UpdateMode.MERGE, "etag": stale, "match_condition": MatchConditions.IfNotModified}),
            ]
        )
    assert exc.value.index == 1
    assert table.get_entity(pk, "1")["v"] == 11
    with pytest.raises(ResourceNotFoundError):
        table.get_entity(pk, "6")


def test_errors_and_problem_responses(service, account):
    svc = service.service(account)
    name = "err" + uuid.uuid4().hex[:8]
    table = svc.create_table(name)
    base = service.base(account)
    raw_table = f"{base}/{name}"

    # Duplicate entity and table.
    table.create_entity({"PartitionKey": "p", "RowKey": "r", "a": 1})
    with pytest.raises(ResourceExistsError):
        table.create_entity({"PartitionKey": "p", "RowKey": "r"})
    with pytest.raises(ResourceExistsError):
        svc.create_table(name)
    with pytest.raises(ResourceNotFoundError):
        table.get_entity("p", "missing")
    with pytest.raises(ResourceNotFoundError):
        service.table("missingtable" + uuid.uuid4().hex[:5], account).get_entity("p", "r")

    # Missing required keys resolves through the SDK to ValueError.
    with pytest.raises(ValueError):
        table.create_entity({"RowKey": "only-row"})
    with pytest.raises(ValueError):
        table.create_entity({"PartitionKey": "only-pk"})

    # Invalid table name resolves through the SDK to ValueError as Azure does.
    with pytest.raises(ValueError):
        service.table("ab", account).create_table()
    with pytest.raises(ValueError):
        service.table("1invalid", account).create_table()

    # Malformed JSON and invalid property types return structured odata errors.
    bad_json = requests.post(
        raw_table,
        data="{not json",
        headers={"Content-Type": "application/json;odata=nometadata"},
        timeout=5,
    )
    assert bad_json.status_code == 400
    assert bad_json.headers["Content-Type"].startswith("application/json")
    assert bad_json.json()["odata.error"]["code"] == "JsonFormatNotSupported"

    bad_type = requests.post(
        raw_table,
        json={"PartitionKey": "p", "RowKey": "badtype", "n": "not-int", "n@odata.type": "Edm.Int32"},
        headers={"Content-Type": "application/json"},
        timeout=5,
    )
    assert bad_type.status_code == 400
    assert bad_type.json()["odata.error"]["code"] == "InvalidValueType"

    nested = requests.post(
        raw_table,
        json={"PartitionKey": "p", "RowKey": "nested", "obj": {"a": 1}},
        headers={"Content-Type": "application/json"},
        timeout=5,
    )
    assert nested.status_code == 400
    assert nested.json()["odata.error"]["code"] == "InvalidValueType"

    unknown_type = requests.post(
        raw_table,
        json={"PartitionKey": "p", "RowKey": "unknown", "x": 1, "x@odata.type": "Edm.Nope"},
        headers={"Content-Type": "application/json"},
        timeout=5,
    )
    assert unknown_type.status_code == 400
    assert unknown_type.json()["odata.error"]["code"] == "InvalidValueType"

    duplicate = requests.post(
        raw_table,
        data='{"PartitionKey":"p","RowKey":"dup","x":1,"x":2}',
        headers={"Content-Type": "application/json"},
        timeout=5,
    )
    assert duplicate.status_code == 400
    assert duplicate.json()["odata.error"]["code"] == "DuplicatePropertiesSpecified"

    too_large_value = requests.post(
        raw_table,
        json={"PartitionKey": "p", "RowKey": "large", "text": "x" * 70000},
        headers={"Content-Type": "application/json"},
        timeout=5,
    )
    assert too_large_value.status_code == 400
    assert too_large_value.json()["odata.error"]["code"] == "PropertyValueTooLarge"

    too_large_entity = requests.post(
        raw_table,
        data=json.dumps({"PartitionKey": "p", "RowKey": "big", "text": "x" * 1100000}),
        headers={"Content-Type": "application/json"},
        timeout=10,
    )
    assert too_large_entity.status_code == 400
    assert too_large_entity.json()["odata.error"]["code"] == "EntityTooLarge"

    # Method and route errors.
    method_not_allowed = requests.put(raw_table, timeout=5)
    assert method_not_allowed.status_code == 405
    assert method_not_allowed.json()["odata.error"]["code"] == "MethodNotAllowed"
    missing_delete = requests.delete(
        f"{raw_table}(PartitionKey='p',RowKey='missing')",
        timeout=5,
    )
    assert missing_delete.status_code == 400
    assert missing_delete.json()["odata.error"]["code"] == "MissingRequiredHeader"
    unknown_route = requests.get(f"{base}/not-a-table-route", timeout=5)
    assert unknown_route.status_code == 405 or unknown_route.status_code == 404
    assert "odata.error" in unknown_route.json()

    bad_filter = requests.get(f"{raw_table}()", params={"$filter": "nope ((("}, timeout=5)
    assert bad_filter.status_code == 400
    assert bad_filter.json()["odata.error"]["code"] == "InvalidInput"

    # A malformed HTTP request line still gets a response and does not kill the server.
    with socket.create_connection(("127.0.0.1", service.port), timeout=5) as sock:
        sock.sendall(b"BROKEN\r\n\r\n")
        reply = sock.recv(4096)
    assert reply.startswith(b"HTTP/1.1 400")
    assert table.get_entity("p", "r")["a"] == 1

    # Raw ETag headers and conditional GET/delete work as expected.
    put = requests.patch(
        f"{raw_table}(PartitionKey='p',RowKey='r')",
        json={"PartitionKey": "p", "RowKey": "r", "a": 2},
        headers={"Content-Type": "application/json"},
        timeout=5,
    )
    assert put.status_code == 204
    etag = put.headers["ETag"]
    assert etag.startswith('W/"datetime')
    not_modified = requests.get(
        f"{raw_table}(PartitionKey='p',RowKey='r')",
        headers={"If-None-Match": etag},
        timeout=5,
    )
    assert not_modified.status_code == 304
    stale_get = requests.get(
        f"{raw_table}(PartitionKey='p',RowKey='r')",
        headers={"If-Match": '"definitely-stale"'},
        timeout=5,
    )
    assert stale_get.status_code == 412
    stale_delete = requests.delete(
        f"{raw_table}(PartitionKey='p',RowKey='r')",
        headers={"If-Match": '"definitely-stale"'},
        timeout=5,
    )
    assert stale_delete.status_code == 412
    ok_delete = requests.delete(
        f"{raw_table}(PartitionKey='p',RowKey='r')",
        headers={"If-Match": "*"},
        timeout=5,
    )
    assert ok_delete.status_code == 204


def test_prefer_header_and_select_raw(service, account):
    svc = service.service(account)
    table = svc.create_table("pref" + uuid.uuid4().hex[:8])
    base = service.base(account)
    url = f"{base}/{table.table_name}"
    no_content = requests.post(
        url,
        json={"PartitionKey": "p", "RowKey": "r", "v": "one"},
        headers={"Content-Type": "application/json", "Prefer": "return-no-content"},
        timeout=5,
    )
    assert no_content.status_code == 204
    assert no_content.headers["Preference-Applied"] == "return-no-content"
    assert no_content.content == b""
    assert no_content.headers["ETag"].startswith('W/"datetime')

    content = requests.post(
        url,
        json={"PartitionKey": "p", "RowKey": "r2", "v": "two"},
        headers={"Content-Type": "application/json", "Prefer": "return-content"},
        timeout=5,
    )
    assert content.status_code == 201
    assert content.headers["Preference-Applied"] == "return-content"
    assert content.json()["PartitionKey"] == "p"
    assert content.json()["v"] == "two"

import json
import time
import urllib.error
import urllib.request
import uuid

import pytest
from azure.core import MatchConditions
from azure.cosmos import PartitionKey
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosBatchOperationError,
    CosmosHttpResponseError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)


def uid(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


@pytest.fixture
def database(client):
    db = client.create_database(uid("db"))
    yield db
    try:
        client.delete_database(db.id)
    except CosmosResourceNotFoundError:
        pass


@pytest.fixture
def container(database):
    c = database.create_container(uid("c"), partition_key=PartitionKey(path="/pk"))
    return c


def test_gateway_discovery_and_health(cosmos_endpoint):
    with urllib.request.urlopen(cosmos_endpoint + "/", timeout=5) as resp:
        assert resp.status == 200
        body = json.loads(resp.read())
    assert body["writableLocations"][0]["databaseAccountEndpoint"].rstrip("/") == cosmos_endpoint
    assert body["readableLocations"][0]["name"]
    assert body["userConsistencyPolicy"]["defaultConsistencyLevel"] == "Session"
    assert body["enableMultipleWriteLocations"] is False


def test_database_and_container_crud(client, database):
    db = database
    assert db.read()["id"] == db.id
    assert db.id in [d["id"] for d in client.list_databases()]
    assert db.id in [
        d["id"] for d in client.query_databases(f"SELECT * FROM root r WHERE r.id = '{db.id}'")
    ]
    with pytest.raises(CosmosResourceExistsError):
        client.create_database(db.id)
    assert client.create_database_if_not_exists(db.id).id == db.id

    name = uid("c")
    created = db.create_container(
        name,
        partition_key=PartitionKey(path="/pk"),
        default_ttl=-1,
        indexing_policy={
            "indexingMode": "consistent",
            "automatic": True,
            "includedPaths": [{"path": "/*"}],
            "excludedPaths": [],
        },
    )
    props = created.read()
    assert props["id"] == name
    assert props["_rid"]
    assert props["_self"].endswith(f"dbs/{db.id}/colls/{name}/")
    assert props["partitionKey"]["paths"] == ["/pk"]
    assert props["defaultTtl"] == -1
    assert props["indexingPolicy"]["indexingMode"] == "consistent"
    assert name in [c["id"] for c in db.list_containers()]
    assert name in [c["id"] for c in db.query_containers(f"SELECT * FROM r WHERE r.id = '{name}'")]
    with pytest.raises(CosmosResourceExistsError):
        db.create_container(name, partition_key=PartitionKey(path="/pk"))
    assert db.create_container_if_not_exists(name, partition_key=PartitionKey(path="/pk")).id == name

    # Replace preserves items and updates container properties.
    created.create_item({"id": "keep", "pk": "p"})
    db.replace_container(
        created,
        partition_key=PartitionKey(path="/pk"),
        default_ttl=60,
        indexing_policy={
            "indexingMode": "consistent",
            "automatic": True,
            "includedPaths": [{"path": "/pk/?"}],
            "excludedPaths": [{"path": "/*"}],
        },
    )
    assert created.read()["defaultTtl"] == 60
    assert created.read_item("keep", "p")["id"] == "keep"

    db.delete_container(name)
    with pytest.raises(CosmosResourceNotFoundError):
        created.read()
    client.delete_database(db.id)
    with pytest.raises(CosmosResourceNotFoundError):
        db.read()


def test_item_crud_partitioning_typed_json_and_etags(container):
    doc = {
        "id": "one",
        "pk": "p1",
        "name": "Ada Lovelace",
        "age": 36,
        "score": 98.5,
        "active": True,
        "note": None,
        "tags": ["math", "code"],
        "nested": {"a": [1, 2, {"b": "c"}], "empty": {}},
        "unicode": "héllo 世界",
    }
    created = container.create_item(doc)
    assert created["id"] == "one"
    assert created["_etag"]
    assert created["_ts"] > 0
    assert created["_self"].endswith("/docs/one/")
    assert created["_rid"]
    assert created["nested"] == doc["nested"]
    assert created["unicode"] == "héllo 世界"
    assert created["note"] is None
    assert created["active"] is True

    read = container.read_item("one", "p1")
    assert read["score"] == 98.5
    assert read["nested"]["a"][2]["b"] == "c"
    assert read.get_response_headers()["etag"] == read["_etag"]

    with pytest.raises(CosmosResourceExistsError):
        container.create_item(doc)
    with pytest.raises(CosmosResourceNotFoundError):
        container.read_item("one", "wrong")
    with pytest.raises(CosmosResourceNotFoundError):
        container.read_item("missing", "p1")

    # Same id is allowed in another logical partition.
    other = container.create_item({"id": "one", "pk": "p2", "name": "Second"})
    assert other["name"] == "Second"
    assert container.read_item("one", "p2")["name"] == "Second"

    upserted = container.upsert_item({"id": "one", "pk": "p1", "name": "Updated", "count": 2})
    assert upserted["name"] == "Updated"
    assert "age" not in upserted
    created_new = container.upsert_item({"id": "fresh", "pk": "p2", "name": "Fresh"})
    assert created_new["name"] == "Fresh"

    current = container.read_item("one", "p1")
    old_etag = current["_etag"]
    current["name"] = "Replaced"
    replaced = container.replace_item(
        "one", current, etag=old_etag, match_condition=MatchConditions.IfNotModified
    )
    assert replaced["name"] == "Replaced"
    assert replaced["_etag"] != old_etag
    with pytest.raises(CosmosAccessConditionFailedError):
        container.replace_item(
            "one", current, etag=old_etag, match_condition=MatchConditions.IfNotModified
        )
    with pytest.raises(CosmosAccessConditionFailedError):
        container.replace_item(
            "one", current, etag="*", match_condition=MatchConditions.IfModified
        )
    with pytest.raises(CosmosResourceNotFoundError):
        container.replace_item("missing", {"id": "missing", "pk": "p1"})
    with pytest.raises(CosmosHttpResponseError) as exc:
        container.replace_item("one", {"id": "different", "pk": "p1"})
    assert exc.value.status_code == 400

    # Conditional delete and missing delete.
    with pytest.raises(CosmosAccessConditionFailedError):
        container.delete_item(
            "one", "p1", etag='"wrong"', match_condition=MatchConditions.IfNotModified
        )
    container.delete_item("one", "p1", etag=replaced["_etag"], match_condition=MatchConditions.IfNotModified)
    with pytest.raises(CosmosResourceNotFoundError):
        container.delete_item("one", "p1")
    assert container.read_item("one", "p2")["name"] == "Second"


def test_item_validation_and_raw_http_errors(database, container, cosmos_endpoint):
    with pytest.raises(CosmosHttpResponseError) as exc:
        container.create_item({"pk": "p"})
    assert exc.value.status_code == 400
    docs_url = f"{cosmos_endpoint}/dbs/{database.id}/colls/{container.id}/docs"
    bad_id = urllib.request.Request(
        docs_url,
        data=b'{"id":"bad/id","pk":"p"}',
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as id_exc:
        urllib.request.urlopen(bad_id, timeout=5)
    assert id_exc.value.code == 400
    req = urllib.request.Request(
        cosmos_endpoint + "/dbs",
        data=b"{not json",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as http_exc:
        urllib.request.urlopen(req, timeout=5)
    assert http_exc.value.code == 400
    assert http_exc.value.headers.get("x-ms-error-code")


def test_sql_queries_parameters_and_aggregates(container):
    for i in range(6):
        container.create_item(
            {
                "id": f"q{i}",
                "pk": f"p{i % 3}",
                "kind": "even" if i % 2 == 0 else "odd",
                "n": i,
                "price": float(i) + 0.5,
                "tags": ["alpha", f"t{i}"],
                "meta": {"rank": 5 - i},
            }
        )

    all_docs = list(container.query_items("SELECT * FROM c", enable_cross_partition_query=True))
    assert len(all_docs) == 6
    paged = list(
        container.query_items(
            "SELECT * FROM c ORDER BY c.id",
            enable_cross_partition_query=True,
            max_item_count=2,
        )
    )
    assert [d["id"] for d in paged] == [f"q{i}" for i in range(6)]
    pages = [
        [d["id"] for d in page]
        for page in container.query_items(
            "SELECT * FROM c ORDER BY c.id",
            enable_cross_partition_query=True,
            max_item_count=2,
        ).by_page()
    ]
    assert pages == [["q0", "q1"], ["q2", "q3"], ["q4", "q5"]]

    params = [{"name": "@kind", "value": "even"}, {"name": "@min", "value": 2}]
    even = list(
        container.query_items(
            "SELECT c.id, c.n FROM c WHERE c.kind = @kind AND c.n >= @min ORDER BY c.n DESC",
            parameters=params,
            enable_cross_partition_query=True,
        )
    )
    assert even == [{"id": "q4", "n": 4}, {"id": "q2", "n": 2}]

    single = list(container.query_items("SELECT * FROM c", partition_key="p1"))
    assert sorted(d["id"] for d in single) == ["q1", "q4"]

    values = list(
        container.query_items(
            "SELECT VALUE c.id FROM c WHERE c.n BETWEEN 1 AND 3 ORDER BY c.id",
            enable_cross_partition_query=True,
        )
    )
    assert values == ["q1", "q2", "q3"]

    top = list(
        container.query_items(
            "SELECT TOP 2 * FROM c ORDER BY c.n DESC",
            enable_cross_partition_query=True,
        )
    )
    assert [d["id"] for d in top] == ["q5", "q4"]
    offset = list(
        container.query_items(
            "SELECT c.id FROM c ORDER BY c.n ASC OFFSET 2 LIMIT 2",
            enable_cross_partition_query=True,
        )
    )
    assert [d["id"] for d in offset] == ["q2", "q3"]

    distinct = list(
        container.query_items(
            "SELECT DISTINCT c.kind FROM c ORDER BY c.kind",
            enable_cross_partition_query=True,
        )
    )
    assert distinct == [{"kind": "even"}, {"kind": "odd"}]

    count = list(
        container.query_items("SELECT VALUE COUNT(1) FROM c", enable_cross_partition_query=True)
    )
    assert count == [6]
    aggregates = list(
        container.query_items(
            "SELECT COUNT(1) AS cnt, SUM(c.n) AS total, MIN(c.n) AS lo, MAX(c.n) AS hi, AVG(c.n) AS avg FROM c",
            enable_cross_partition_query=True,
        )
    )[0]
    assert aggregates == {"cnt": 6, "total": 15.0, "lo": 0, "hi": 5, "avg": 2.5}

    funcs = list(
        container.query_items(
            "SELECT c.id FROM c WHERE ARRAY_CONTAINS(c.tags, 'alpha') "
            "AND STARTSWITH(c.id, 'q') AND IS_DEFINED(c.meta.rank) "
            "AND c.id IN ('q0','q2','q4') AND c.id LIKE 'q%' ORDER BY c.id",
            enable_cross_partition_query=True,
        )
    )
    assert [d["id"] for d in funcs] == ["q0", "q2", "q4"]
    upper = list(
        container.query_items(
            "SELECT VALUE UPPER(c.kind) FROM c WHERE c.id = 'q1'",
            enable_cross_partition_query=True,
        )
    )
    assert upper == ["ODD"]
    index = list(
        container.query_items(
            "SELECT VALUE ARRAY_CONTAINS(c.tags, 't3') FROM c WHERE c.id = 'q3'",
            enable_cross_partition_query=True,
        )
    )
    assert index == [True]
    nested = list(
        container.query_items(
            "SELECT c.meta.rank AS r, c.tags[1] AS t FROM c WHERE c.id = 'q1'",
            enable_cross_partition_query=True,
        )
    )
    assert nested == [{"r": 4, "t": "t1"}]

    with pytest.raises(CosmosHttpResponseError) as exc:
        list(container.query_items("SELECT FROM WHERE", enable_cross_partition_query=True))
    assert exc.value.status_code == 400


def test_feed_pagination(client, database):
    created = []
    for i in range(5):
        name = f"pg{uuid.uuid4().hex[:6]}{i}"
        database.create_container(name, partition_key=PartitionKey(path="/pk"))
        created.append(name)
    pages = []
    for page in database.list_containers(max_item_count=2).by_page():
        pages.append([c["id"] for c in page])
    flat = [x for page in pages for x in page]
    assert all(len(page) <= 2 for page in pages)
    assert sorted(flat) == sorted([c["id"] for c in database.list_containers()])
    assert len(list(client.list_databases(max_item_count=1))) >= 1

    container = database.create_container(uid("all"), partition_key=PartitionKey(path="/pk"))
    for i in range(5):
        container.create_item({"id": f"i{i}", "pk": "p"})
    listed = list(container.read_all_items(max_item_count=2))
    assert sorted(x["id"] for x in listed) == [f"i{i}" for i in range(5)]


def test_patch_operations_conditions_and_errors(container):
    container.create_item(
        {
            "id": "p",
            "pk": "k",
            "name": "orig",
            "count": 1,
            "arr": [1, 2, 3],
            "obj": {"x": 1},
            "src": {"v": 7},
            "remove_me": True,
        }
    )
    patched = container.patch_item(
        "p",
        "k",
        [
            {"op": "add", "path": "/color", "value": "red"},
            {"op": "replace", "path": "/name", "value": "new"},
            {"op": "incr", "path": "/count", "value": 4},
            {"op": "set", "path": "/obj/y", "value": [1, 2]},
            {"op": "add", "path": "/arr/-", "value": 4},
            {"op": "add", "path": "/arr/1", "value": 9},
            {"op": "remove", "path": "/arr/0"},
            {"op": "remove", "path": "/remove_me"},
            {"op": "move", "from": "/src", "path": "/dst"},
            {"op": "copy", "from": "/obj", "path": "/obj2"},
        ],
    )
    assert patched["color"] == "red"
    assert patched["name"] == "new"
    assert patched["count"] == 5
    assert patched["obj"] == {"x": 1, "y": [1, 2]}
    assert patched["arr"] == [9, 2, 3, 4]
    assert "remove_me" not in patched
    assert "src" not in patched
    assert patched["dst"] == {"v": 7}
    assert patched["obj2"] == {"x": 1, "y": [1, 2]}

    # Conditional patch uses a SQL predicate and returns 412 when unsatisfied.
    with pytest.raises(CosmosAccessConditionFailedError):
        container.patch_item(
            "p",
            "k",
            [{"op": "set", "path": "/count", "value": 99}],
            filter_predicate="from c where c.count = 12345",
        )
    ok = container.patch_item(
        "p",
        "k",
        [{"op": "set", "path": "/count", "value": 99}],
        filter_predicate="from c where c.count = 5",
    )
    assert ok["count"] == 99
    with pytest.raises(CosmosHttpResponseError) as exc:
        container.patch_item("p", "k", [{"op": "replace", "path": "/missing", "value": 1}])
    assert exc.value.status_code == 400
    with pytest.raises(CosmosResourceNotFoundError):
        container.patch_item("missing", "k", [{"op": "set", "path": "/x", "value": 1}])
    with pytest.raises(CosmosAccessConditionFailedError):
        container.patch_item(
            "p", "k", [{"op": "set", "path": "/x", "value": 1}], etag='"wrong"',
            match_condition=MatchConditions.IfNotModified,
        )


def test_transactional_batches_and_rollback(container):
    container.create_item({"id": "r1", "pk": "bp", "v": 1})
    container.create_item({"id": "d1", "pk": "bp", "v": 2})
    container.create_item({"id": "r2", "pk": "bp", "v": 2})
    result = container.execute_item_batch(
        [
            ("create", ({"id": "b1", "pk": "bp", "v": 1},)),
            ("upsert", ({"id": "b2", "pk": "bp", "v": 2},)),
            ("read", ("r1",)),
            ("replace", ("r1", {"id": "r1", "pk": "bp", "v": 10})),
            ("patch", ("r2", [{"op": "set", "path": "/v", "value": 3}])),
            ("delete", ("d1",)),
        ],
        partition_key="bp",
    )
    assert [r["statusCode"] for r in result] == [201, 201, 200, 200, 200, 204]
    assert result[2]["resourceBody"]["v"] == 1
    assert result[3]["resourceBody"]["v"] == 10
    assert result[4]["resourceBody"]["v"] == 3
    assert container.read_item("r1", "bp")["v"] == 10
    assert container.read_item("r2", "bp")["v"] == 3
    with pytest.raises(CosmosResourceNotFoundError):
        container.read_item("d1", "bp")

    # A duplicate create fails atomically and reports the failing index.
    with pytest.raises(CosmosBatchOperationError) as exc:
        container.execute_item_batch(
            [
                ("create", ({"id": "not_committed", "pk": "bp"},)),
                ("create", ({"id": "b1", "pk": "bp"},)),
            ],
            partition_key="bp",
        )
    assert exc.value.status_code == 409
    assert exc.value.error_index == 1
    assert exc.value.operation_responses[1]["statusCode"] == 409
    assert exc.value.operation_responses[0]["statusCode"] == 424
    with pytest.raises(CosmosResourceNotFoundError):
        container.read_item("not_committed", "bp")

    # Partition key mismatch is rejected at the offending operation.
    with pytest.raises(CosmosBatchOperationError) as exc:
        container.execute_item_batch(
            [
                ("create", ({"id": "other_pk", "pk": "bp"},)),
                ("create", ({"id": "wrong_pk", "pk": "different"},)),
            ],
            partition_key="bp",
        )
    assert exc.value.status_code == 400
    assert exc.value.error_index == 1
    with pytest.raises(CosmosResourceNotFoundError):
        container.read_item("other_pk", "bp")

    # ETag conditions inside a batch.
    etag = container.read_item("r1", "bp")["_etag"]
    ok_batch = container.execute_item_batch(
        [
            (
                "replace",
                ("r1", {"id": "r1", "pk": "bp", "v": 11}),
                {"if_match_etag": etag},
            )
        ],
        partition_key="bp",
    )
    assert ok_batch[0]["statusCode"] == 200
    with pytest.raises(CosmosBatchOperationError) as exc:
        container.execute_item_batch(
            [
                (
                    "replace",
                    ("r1", {"id": "r1", "pk": "bp", "v": 12}),
                    {"if_match_etag": etag},
                )
            ],
            partition_key="bp",
        )
    assert exc.value.status_code == 412


def test_ttl_default_and_item_override(database):
    c = database.create_container(
        uid("ttl"),
        partition_key=PartitionKey(path="/pk"),
        default_ttl=1,
    )
    c.create_item({"id": "short", "pk": "p"})
    c.create_item({"id": "forever", "pk": "p", "ttl": -1})
    c.upsert_item({"id": "custom", "pk": "p", "ttl": 1})
    assert c.read_item("short", "p")["id"] == "short"
    time.sleep(1.3)
    remaining = sorted(x["id"] for x in c.read_all_items())
    assert remaining == ["forever"]
    with pytest.raises(CosmosResourceNotFoundError):
        c.read_item("short", "p")

    disabled = database.create_container(uid("nottl"), partition_key=PartitionKey(path="/pk"))
    disabled.create_item({"id": "stays", "pk": "p", "ttl": 1})
    time.sleep(0.2)
    assert disabled.read_item("stays", "p")["id"] == "stays"


def test_multi_hash_partition_key_and_feed_ranges(database):
    c = database.create_container(
        uid("mh"),
        partition_key=PartitionKey(path=["/account", "/kind"], kind="MultiHash"),
    )
    c.create_item({"id": "x", "account": "A", "kind": "k1", "v": 1})
    c.create_item({"id": "y", "account": "A", "kind": "k2", "v": 2})
    assert c.read_item("x", ["A", "k1"])["v"] == 1
    rows = list(c.query_items("SELECT * FROM c", partition_key=["A", "k1"]))
    assert [r["id"] for r in rows] == ["x"]
    assert c.read_items([("x", ["A", "k1"]), ("y", ["A", "k2"])])
    ranges = list(c.read_feed_ranges())
    assert len(ranges) == 1

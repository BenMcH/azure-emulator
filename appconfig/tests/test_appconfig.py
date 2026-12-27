import base64
import json
import os
import socket
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests
from azure.appconfiguration import (
    AzureAppConfigurationClient,
    ConfigurationSetting,
    ConfigurationSettingsFilter,
    ResourceReadOnlyError,
    SnapshotStatus,
)
from azure.core import MatchConditions
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
)


ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_port(port: int, proc: subprocess.Popen, log_path: Path) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"appconfig server exited early:\n{log_path.read_text()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"appconfig server did not listen on port {port}\n{log_path.read_text()}")


@pytest.fixture(scope="session")
def appconfig_server(tmp_path_factory):
    if port := os.getenv("TEST_APPCONFIG_PORT"):
        yield f"http://127.0.0.1:{int(port)}"
        return
    port = free_port()
    log_path = tmp_path_factory.mktemp("appconfig") / "server.log"
    env = os.environ.copy()
    env["APPCONFIG_PORT"] = str(port)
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


@pytest.fixture(scope="session")
def client(appconfig_server):
    secret = base64.b64encode(b"local-test-secret").decode()
    connection_string = f"Endpoint={appconfig_server};Id=local;Secret={secret}"
    return AzureAppConfigurationClient.from_connection_string(connection_string)


@pytest.fixture
def prefix() -> str:
    return "t" + uuid.uuid4().hex[:10]


def make_setting(key, label=None, value=None, **kwargs):
    return ConfigurationSetting(key=key, label=label, value=value, **kwargs)


def test_key_value_roundtrip_and_isolation(client, prefix):
    key = f"{prefix}:database/host"
    setting = make_setting(
        key,
        label="prod",
        value="db.internal",
        content_type="text/plain",
        tags={"env": "prod", "team": "platform"},
        description="primary host",
    )
    added = client.add_configuration_setting(setting)
    assert added.key == key
    assert added.label == "prod"
    assert added.value == "db.internal"
    assert added.content_type == "text/plain"
    assert added.tags == {"env": "prod", "team": "platform"}
    assert added.description == "primary host"
    assert added.read_only is False
    assert added.etag
    assert added.last_modified is not None

    other_label = client.add_configuration_setting(make_setting(key, label="staging", value="stage.internal"))
    no_label = client.add_configuration_setting(make_setting(key, value="default.internal"))
    assert other_label.value == "stage.internal"
    assert no_label.label is None
    assert no_label.value == "default.internal"

    assert client.get_configuration_setting(key, label="prod").value == "db.internal"
    assert client.get_configuration_setting(key, label="staging").value == "stage.internal"
    assert client.get_configuration_setting(key).value == "default.internal"
    assert client.get_configuration_setting(key).label is None

    with pytest.raises(ResourceExistsError):
        client.add_configuration_setting(make_setting(key, label="prod", value="duplicate"))

    # The URL-encoded key round-trips through GET and DELETE.
    deleted = client.delete_configuration_setting(key, label="prod")
    assert deleted is not None
    assert deleted.value == "db.internal"
    with pytest.raises(ResourceNotFoundError):
        client.get_configuration_setting(key, label="prod")
    assert client.get_configuration_setting(key).value == "default.internal"
    assert client.delete_configuration_setting(key, label="prod") is None


def test_unicode_and_escaped_values_roundtrip(client, prefix):
    key = f"{prefix}:unicode"
    value = 'line 1\nline 2\t"quoted" \\ slash ü 日本語 😀'
    tags = {"owner": "Renée", "quote": 'a"b'}
    added = client.add_configuration_setting(
        make_setting(key, label="dev", value=value, content_type="application/json", tags=tags, description="démo")
    )
    fetched = client.get_configuration_setting(key, label="dev")
    assert fetched.value == value
    assert fetched.tags == tags
    assert fetched.content_type == "application/json"
    assert fetched.description == "démo"
    assert added.etag == fetched.etag


def test_large_value_roundtrip(client, prefix):
    key = f"{prefix}:large"
    value = "0123456789abcdef" * 4096  # 64 KiB, larger than one socket read
    client.add_configuration_setting(make_setting(key, value=value))
    fetched = client.get_configuration_setting(key)
    assert fetched.value == value
    assert len(fetched.value) == 65536


def test_listing_filters_keys_labels_and_tags(client, prefix):
    items = [
        (f"{prefix}:alpha", "prod", "1", {"env": "prod", "tier": "web"}),
        (f"{prefix}:alpine", "prod", "2", {"env": "prod", "tier": "web"}),
        (f"{prefix}:beta", "staging", "3", {"env": "staging", "tier": "api"}),
        (f"{prefix}:gamma", None, "4", {"env": "prod", "tier": "api"}),
    ]
    for key, label, value, tags in items:
        client.add_configuration_setting(make_setting(key, label=label, value=value, tags=tags))

    listed = list(client.list_configuration_settings(key_filter=f"{prefix}:*"))
    assert [(s.key, s.label, s.value) for s in listed] == [
        (f"{prefix}:alpha", "prod", "1"),
        (f"{prefix}:alpine", "prod", "2"),
        (f"{prefix}:beta", "staging", "3"),
        (f"{prefix}:gamma", None, "4"),
    ]

    assert [s.key for s in client.list_configuration_settings(key_filter=f"{prefix}:alpha")] == [f"{prefix}:alpha"]
    assert sorted(s.key for s in client.list_configuration_settings(key_filter=f"{prefix}:alpha,{prefix}:gamma")) == [
        f"{prefix}:alpha",
        f"{prefix}:gamma",
    ]
    assert [s.key for s in client.list_configuration_settings(key_filter=f"{prefix}:alp*")] == [
        f"{prefix}:alpha",
        f"{prefix}:alpine",
    ]

    prod = list(client.list_configuration_settings(label_filter="prod", key_filter=f"{prefix}:*"))
    assert sorted(s.key for s in prod) == [f"{prefix}:alpha", f"{prefix}:alpine"]
    wildcard = list(client.list_configuration_settings(label_filter="sta*", key_filter=f"{prefix}:*"))
    assert [s.key for s in wildcard] == [f"{prefix}:beta"]
    unlabeled = list(client.list_configuration_settings(label_filter="\0", key_filter=f"{prefix}:*"))
    assert [s.key for s in unlabeled] == [f"{prefix}:gamma"]
    assert client.get_configuration_setting(f"{prefix}:gamma", label="\0").value == "4"

    env_prod = list(client.list_configuration_settings(tags_filter=["env=prod"], key_filter=f"{prefix}:*"))
    assert sorted(s.key for s in env_prod) == [f"{prefix}:alpha", f"{prefix}:alpine", f"{prefix}:gamma"]
    both_tags = list(
        client.list_configuration_settings(tags_filter=["env=prod", "tier=api"], key_filter=f"{prefix}:*")
    )
    assert [s.key for s in both_tags] == [f"{prefix}:gamma"]
    assert list(client.list_configuration_settings(tags_filter=["env=missing"], key_filter=f"{prefix}:*")) == []
    assert len(list(client.list_configuration_settings(tags_filter=[], key_filter=f"{prefix}:*"))) == 4

    selected = list(
        client.list_configuration_settings(key_filter=f"{prefix}:alpha", fields=["key", "value"])
    )
    assert len(selected) == 1
    assert selected[0].key == f"{prefix}:alpha"
    assert selected[0].value == "1"
    assert selected[0].label is None


def test_labels_listing_and_filtering(client, prefix):
    label_a = f"{prefix}-prod"
    label_b = f"{prefix}-staging"
    client.add_configuration_setting(make_setting(f"{prefix}:one", label=label_a, value="a"))
    client.add_configuration_setting(make_setting(f"{prefix}:two", label=label_b, value="b"))
    client.add_configuration_setting(make_setting(f"{prefix}:three", label=label_a, value="c"))
    client.add_configuration_setting(make_setting(f"{prefix}:four", value="unlabeled"))

    labels = [l.name for l in client.list_labels(name=f"{prefix}-*")]
    assert labels == [label_a, label_b]
    assert label_a in [l.name for l in client.list_labels()]
    only_prod = [l.name for l in client.list_labels(name=f"{prefix}-prod")]
    assert only_prod == [label_a]
    wildcard = [l.name for l in client.list_labels(name=f"{prefix}-st*")]
    assert wildcard == [label_b]

    # Deleting the only staging setting removes the label from the live label list.
    client.delete_configuration_setting(f"{prefix}:two", label=label_b)
    assert [l.name for l in client.list_labels(name=f"{prefix}-*")] == [label_a]


def test_revisions_and_keys_listing(client, prefix):
    key = f"{prefix}:rev"
    first = client.add_configuration_setting(make_setting(key, label="prod", value="v1"))
    second = client.set_configuration_setting(
        make_setting(key, label="prod", value="v2"),
        match_condition=MatchConditions.IfNotModified,
        etag=first.etag,
    )
    client.set_configuration_setting(make_setting(key, label="prod", value="v3"))

    revisions = list(client.list_revisions(key_filter=key, label_filter="prod"))
    assert [r.value for r in revisions] == ["v1", "v2", "v3"]
    assert [r.etag for r in revisions] == [first.etag, second.etag, revisions[2].etag]
    assert len(set(r.etag for r in revisions)) == 3
    assert list(client.list_revisions(key_filter=f"{prefix}:missing")) == []

    labels = {r.label for r in client.list_revisions(key_filter=f"{prefix}:*")}
    assert labels == {"prod"}

    # Raw keys endpoint returns distinct keys.
    response = requests.get(
        client._impl._config.endpoint.rstrip("/") + "/keys",
        params={"api-version": "2026-04-01", "name": f"{prefix}:*"},
        timeout=5,
    )
    assert response.status_code == 200
    assert response.json() == {"items": [{"name": key}]}
    assert response.headers["Content-Type"].startswith("application/vnd.microsoft.appconfig.keyset+json")


def test_etag_conditions_and_conflicts(client, prefix, appconfig_server):
    key = f"{prefix}:etag"
    created = client.add_configuration_setting(make_setting(key, value="one"))
    updated = client.set_configuration_setting(
        make_setting(key, value="two"),
        match_condition=MatchConditions.IfNotModified,
        etag=created.etag,
    )
    assert updated.etag != created.etag

    with pytest.raises(ResourceModifiedError):
        client.set_configuration_setting(
            make_setting(key, value="stale"),
            match_condition=MatchConditions.IfNotModified,
            etag=created.etag,
        )

    # Conditional GET returns None on a matching If-None-Match (304).
    assert (
        client.get_configuration_setting(
            key,
            etag=updated.etag,
            match_condition=MatchConditions.IfModified,
        )
        is None
    )
    unchanged = client.get_configuration_setting(
        key,
        etag=updated.etag,
        match_condition=MatchConditions.IfNotModified,
    )
    assert unchanged.value == "two"
    with pytest.raises(ResourceModifiedError):
        client.get_configuration_setting(
            key,
            etag=created.etag,
            match_condition=MatchConditions.IfNotModified,
        )

    with pytest.raises(ResourceModifiedError):
        client.delete_configuration_setting(
            key,
            etag=created.etag,
            match_condition=MatchConditions.IfNotModified,
        )
    deleted = client.delete_configuration_setting(
        key,
        etag=updated.etag,
        match_condition=MatchConditions.IfNotModified,
    )
    assert deleted is not None and deleted.value == "two"

    # Raw ETag headers, Sync-Token, HEAD and conditional list responses.
    raw_key = f"{prefix}:raw-etag"
    put = requests.put(
        f"{appconfig_server}/kv/{raw_key}",
        params={"api-version": "2026-04-01"},
        json={"key": raw_key, "value": "raw"},
        timeout=5,
    )
    assert put.status_code == 200
    etag = put.headers["ETag"]
    assert etag.startswith('"') and etag.endswith('"')
    assert put.json()["etag"] == etag.strip('"')
    assert put.headers["Sync-Token"].startswith("appconfig=1;sn=")

    head = requests.head(
        f"{appconfig_server}/kv/{raw_key}",
        params={"api-version": "2026-04-01"},
        timeout=5,
    )
    assert head.status_code == 200
    assert head.headers["ETag"] == etag
    assert head.content == b""

    not_modified = requests.get(
        f"{appconfig_server}/kv/{raw_key}",
        params={"api-version": "2026-04-01"},
        headers={"If-None-Match": etag},
        timeout=5,
    )
    assert not_modified.status_code == 304
    assert not_modified.headers["ETag"] == etag
    assert not_modified.content == b""

    stale_get = requests.get(
        f"{appconfig_server}/kv/{raw_key}",
        params={"api-version": "2026-04-01"},
        headers={"If-Match": '"definitely-stale"'},
        timeout=5,
    )
    assert stale_get.status_code == 412

    first_page = requests.get(
        f"{appconfig_server}/kv",
        params={"api-version": "2026-04-01", "key": f"{prefix}:*"},
        timeout=5,
    )
    page_etag = first_page.headers["ETag"]
    same_page = requests.get(
        f"{appconfig_server}/kv",
        params={"api-version": "2026-04-01", "key": f"{prefix}:*"},
        headers={"If-None-Match": page_etag},
        timeout=5,
    )
    assert same_page.status_code == 304
    assert same_page.headers["ETag"] == page_etag
    requests.put(
        f"{appconfig_server}/kv/{raw_key}",
        params={"api-version": "2026-04-01"},
        json={"key": raw_key, "value": "changed"},
        timeout=5,
    )
    changed_page = requests.get(
        f"{appconfig_server}/kv",
        params={"api-version": "2026-04-01", "key": f"{prefix}:*"},
        headers={"If-None-Match": page_etag},
        timeout=5,
    )
    assert changed_page.status_code == 200
    assert changed_page.headers["ETag"] != page_etag


def test_locks_and_read_only_errors(client, prefix):
    key = f"{prefix}:locked"
    setting = client.add_configuration_setting(make_setting(key, label="prod", value="before"))
    locked = client.set_read_only(setting)
    assert locked.read_only is True
    assert locked.etag != setting.etag

    fetched = client.get_configuration_setting(key, label="prod")
    assert fetched.read_only is True
    assert fetched.value == "before"

    with pytest.raises(ResourceReadOnlyError):
        client.set_configuration_setting(make_setting(key, label="prod", value="blocked"))
    with pytest.raises(ResourceReadOnlyError):
        client.delete_configuration_setting(key, label="prod")

    with pytest.raises(ResourceModifiedError):
        client.set_read_only(setting, match_condition=MatchConditions.IfNotModified)
    # The stale etag above did not alter lock state; locking again is idempotent.
    relocked = client.set_read_only(fetched)
    assert relocked.read_only is True
    assert relocked.etag == fetched.etag

    unlocked = client.set_read_only(fetched, read_only=False)
    assert unlocked.read_only is False
    assert unlocked.etag != fetched.etag
    updated = client.set_configuration_setting(make_setting(key, label="prod", value="after"))
    assert updated.value == "after"
    assert updated.read_only is False

    with pytest.raises(ResourceNotFoundError):
        client.set_read_only(make_setting(f"{prefix}:missing", value="x"))
    with pytest.raises(ResourceNotFoundError):
        client.set_read_only(make_setting(f"{prefix}:missing", value="x"), read_only=False)


def test_errors_and_problem_json(client, prefix, appconfig_server):
    missing_key = f"{prefix}:missing"
    with pytest.raises(ResourceNotFoundError) as exc:
        client.get_configuration_setting(missing_key)
    assert exc.value.status_code == 404
    assert client.delete_configuration_setting(missing_key) is None

    # Duplicate add maps to ResourceExistsError.
    client.add_configuration_setting(make_setting(missing_key, value="x"))
    with pytest.raises(ResourceExistsError):
        client.add_configuration_setting(make_setting(missing_key, value="y"))

    # Invalid key (% is reserved by App Configuration).
    with pytest.raises(HttpResponseError) as bad_key:
        client.add_configuration_setting(make_setting(f"{prefix}:bad%key", value="x"))
    assert bad_key.value.status_code == 400

    # Raw malformed JSON and invalid tag types return problem+json 400.
    bad_json = requests.put(
        f"{appconfig_server}/kv/{prefix}:badjson",
        params={"api-version": "2026-04-01"},
        data="{not json",
        headers={"Content-Type": "application/json"},
        timeout=5,
    )
    assert bad_json.status_code == 400
    assert bad_json.headers["Content-Type"].startswith("application/problem+json")
    problem = bad_json.json()
    assert problem["status"] == 400
    assert problem["title"] == "Bad Request"
    assert "detail" in problem and "type" in problem

    bad_tags = requests.put(
        f"{appconfig_server}/kv/{prefix}:badtags",
        params={"api-version": "2026-04-01"},
        json={"key": f"{prefix}:badtags", "value": "v", "tags": ["not", "an", "object"]},
        timeout=5,
    )
    assert bad_tags.status_code == 400
    assert bad_tags.headers["Content-Type"].startswith("application/problem+json")

    method_not_allowed = requests.post(
        f"{appconfig_server}/kv",
        params={"api-version": "2026-04-01"},
        timeout=5,
    )
    assert method_not_allowed.status_code == 405
    assert method_not_allowed.headers["Content-Type"].startswith("application/problem+json")

    unknown = requests.get(f"{appconfig_server}/not-a-route", timeout=5)
    assert unknown.status_code == 404
    assert unknown.headers["Content-Type"].startswith("application/problem+json")

    # A malformed request line still gets a clean 400 response instead of killing the server.
    with socket.create_connection(("127.0.0.1", int(appconfig_server.rsplit(":", 1)[1])), timeout=5) as sock:
        sock.sendall(b"BROKEN\r\n\r\n")
        reply = sock.recv(4096)
    assert reply.startswith(b"HTTP/1.1 400")

    # Service is still healthy after errors.
    assert client.delete_configuration_setting(missing_key) is not None


def test_default_timestamps_are_utc(client, prefix):
    setting = client.add_configuration_setting(make_setting(f"{prefix}:time", value="now"))
    assert isinstance(setting.last_modified, datetime)
    assert setting.last_modified.tzinfo is not None
    assert setting.last_modified.utcoffset() == timezone.utc.utcoffset(setting.last_modified)

def test_snapshots_immutable_filter_view_archive_and_recover(client, prefix):
    for key, label, value in [
        (f"{prefix}:one", "prod", "1"),
        (f"{prefix}:two", "prod", "2"),
        (f"{prefix}:three", "dev", "3"),
    ]:
        client.add_configuration_setting(
            make_setting(key, label=label, value=value, tags={"env": label})
        )

    name = f"{prefix}-snapshot"
    created = client.begin_create_snapshot(
        name=name,
        filters=[ConfigurationSettingsFilter(key=f"{prefix}:*", label="prod")],
        composition_type="key_label",
        tags={"owner": "tests"},
        description="snapshot test",
    ).result()
    assert created.name == name
    assert created.status == SnapshotStatus.READY
    assert created.composition_type == "key_label"
    assert created.items_count == 2
    assert created.size > 0
    assert created.tags == {"owner": "tests"}
    assert created.description == "snapshot test"
    assert created.etag

    fetched = client.get_snapshot(name)
    assert fetched.name == name
    assert fetched.items_count == 2
    assert len(fetched.filters) == 1
    assert fetched.filters[0].key == f"{prefix}:*"
    assert fetched.filters[0].label == "prod"

    listed = [s.name for s in client.list_snapshots(name=f"{prefix}-*")]
    assert listed == [name]
    assert [s.name for s in client.list_snapshots(status=[SnapshotStatus.READY], name=f"{prefix}-*")] == [name]
    assert list(client.list_snapshots(status=[SnapshotStatus.ARCHIVED], name=f"{prefix}-*")) == []

    items = list(client.list_configuration_settings(snapshot_name=name))
    assert [(s.key, s.label, s.value) for s in items] == [
        (f"{prefix}:one", "prod", "1"),
        (f"{prefix}:two", "prod", "2"),
    ]

    # Updating the live key-value does not modify the snapshot.
    client.set_configuration_setting(make_setting(f"{prefix}:one", label="prod", value="changed"))
    snapshot_items = list(client.list_configuration_settings(snapshot_name=name))
    assert [s.value for s in snapshot_items] == ["1", "2"]

    archived = client.archive_snapshot(name)
    assert archived.status == SnapshotStatus.ARCHIVED
    assert archived.etag != fetched.etag
    assert archived.expires is not None
    assert [s.name for s in client.list_snapshots(status=[SnapshotStatus.ARCHIVED], name=f"{prefix}-*")] == [name]

    with pytest.raises(ResourceModifiedError):
        client.recover_snapshot(name, etag=fetched.etag, match_condition=MatchConditions.IfNotModified)

    recovered = client.recover_snapshot(name, etag=archived.etag, match_condition=MatchConditions.IfNotModified)
    assert recovered.status == SnapshotStatus.READY

    with pytest.raises(ResourceExistsError):
        client.begin_create_snapshot(
            name=name,
            filters=[ConfigurationSettingsFilter(key="*")],
        ).result()
    with pytest.raises(ResourceNotFoundError):
        client.get_snapshot(f"{prefix}-missing")

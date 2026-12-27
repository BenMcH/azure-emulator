import os
import ssl
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceNotFoundError,
)
from azure.keyvault.secrets import SecretClient


def unique(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def test_challenge_auth_requires_bearer_token(vault_url):
    context = ssl._create_unverified_context()
    req = urllib.request.Request(f"{vault_url}/secrets", method="GET")
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, context=context, timeout=5)
    assert exc_info.value.code == 401
    challenge = exc_info.value.headers.get("WWW-Authenticate")
    assert challenge is not None
    assert challenge.startswith("Bearer ")
    assert "authorization=" in challenge
    assert "resource=" in challenge


def test_credential_scope_and_set_get(client, credential):
    name = unique("basic")
    secret = client.set_secret(
        name,
        "s3cret-value",
        tags={"env": "test", "team": "kv"},
        content_type="text/plain",
    )
    assert secret.name == name
    assert secret.value == "s3cret-value"
    assert secret.properties.version
    assert len(secret.properties.version) == 32
    assert secret.properties.enabled is True
    assert secret.properties.tags == {"env": "test", "team": "kv"}
    assert secret.properties.content_type == "text/plain"
    assert secret.properties.created_on is not None
    assert secret.properties.updated_on is not None
    assert secret.properties.recovery_level == "Recoverable+Purgeable"
    assert secret.properties.id.startswith(f"{client.vault_url}/secrets/{name}/")

    fetched = client.get_secret(name)
    assert fetched.value == "s3cret-value"
    assert fetched.properties.tags == {"env": "test", "team": "kv"}

    by_version = client.get_secret(name, secret.properties.version)
    assert by_version.value == "s3cret-value"
    assert by_version.properties.version == secret.properties.version

    assert credential.calls
    scopes, kwargs = credential.calls[0]
    assert scopes and scopes[0].endswith("/.default")
    assert kwargs.get("enable_cae") is True


def test_empty_and_unicode_values_round_trip(client):
    name = unique("unicode")
    value = ""
    client.set_secret(name, value)
    assert client.get_secret(name).value == ""
    value = "héllo-世界-\n\t-$\"quoted\"\\slash"
    client.set_secret(name, value)
    assert client.get_secret(name).value == value


def test_versions_and_latest(client):
    name = unique("versions")
    created = []
    for value in ("one", "two", "three"):
        secret = client.set_secret(name, value, tags={"v": value})
        created.append(secret.properties.version)
    assert len(set(created)) == 3

    assert client.get_secret(name).value == "three"
    for version, expected in zip(created, ("one", "two", "three")):
        got = client.get_secret(name, version)
        assert got.value == expected
        assert got.properties.version == version
        assert got.properties.tags == {"v": expected}

    listed = list(client.list_properties_of_secret_versions(name))
    assert {p.version for p in listed} == set(created)
    assert all(p.name == name for p in listed)
    assert len(listed) == 3


def test_list_secrets_metadata_without_values(client):
    names = [unique(f"list-{i}") for i in range(3)]
    for i, name in enumerate(names):
        client.set_secret(name, f"value-{i}", tags={"i": str(i)})
    listed = list(client.list_properties_of_secrets())
    by_name = {p.name: p for p in listed}
    for i, name in enumerate(names):
        assert name in by_name
        prop = by_name[name]
        assert prop.tags == {"i": str(i)}
        assert prop.version is None
        assert prop.id == f"{client.vault_url}/secrets/{name}"


def test_update_properties_tags_content_type_and_enabled(client):
    name = unique("update")
    initial = client.set_secret(name, "value", tags={"old": "yes"})
    version = initial.properties.version

    updated = client.update_secret_properties(
        name,
        tags={"new": "yes"},
        content_type="application/json",
    )
    assert updated.name == name
    assert updated.version == version
    assert updated.tags == {"new": "yes"}
    assert updated.content_type == "application/json"
    assert updated.enabled is True

    # Updating properties does not change the secret value.
    assert client.get_secret(name).value == "value"

    disabled = client.update_secret_properties(name, enabled=False)
    assert disabled.enabled is False
    with pytest.raises(HttpResponseError) as exc_info:
        client.get_secret(name)
    assert exc_info.value.status_code == 403
    assert exc_info.value.model.error.code == "SecretDisabled"

    reenabled = client.update_secret_properties(name, enabled=True)
    assert reenabled.enabled is True
    assert client.get_secret(name).value == "value"

    cleared = client.update_secret_properties(name, tags={})
    assert cleared.tags in ({}, None)
    assert cleared.content_type == "application/json"
    got = client.get_secret(name)
    assert got.properties.tags in ({}, None)
    assert got.properties.content_type == "application/json"


def test_update_specific_version_does_not_change_latest(client):
    name = unique("update-version")
    v1 = client.set_secret(name, "one", tags={"which": "one"})
    v2 = client.set_secret(name, "two", tags={"which": "two"})

    client.update_secret_properties(
        name,
        v1.properties.version,
        tags={"which": "one-updated"},
        content_type="text/custom",
    )
    old = client.get_secret(name, v1.properties.version)
    latest = client.get_secret(name)
    assert old.properties.tags == {"which": "one-updated"}
    assert old.properties.content_type == "text/custom"
    assert old.value == "one"
    assert latest.value == "two"
    assert latest.properties.tags == {"which": "two"}
    assert latest.properties.version == v2.properties.version


def test_delete_get_list_recover_purge(client):
    name = unique("delete")
    created = client.set_secret(name, "to-delete", tags={"kind": "delete"})
    assert client.get_secret(name).value == "to-delete"

    poller = client.begin_delete_secret(name)
    deleted = poller.result()
    assert deleted.name == name
    assert deleted.properties.tags == {"kind": "delete"}
    assert deleted.deleted_date is not None
    assert deleted.scheduled_purge_date is not None
    assert deleted.recovery_id is not None
    assert deleted.recovery_id.endswith(f"/deletedsecrets/{name}")
    poller.wait()

    with pytest.raises(ResourceNotFoundError):
        client.get_secret(name)
    with pytest.raises(ResourceNotFoundError):
        list(client.list_properties_of_secret_versions(name))

    fetched_deleted = client.get_deleted_secret(name)
    assert fetched_deleted.name == name
    assert fetched_deleted.deleted_date is not None
    deleted_list = list(client.list_deleted_secrets())
    assert name in [item.name for item in deleted_list]

    recover = client.begin_recover_deleted_secret(name)
    recovered = recover.result()
    assert recovered.name == name
    assert recovered.version == created.properties.version
    recover.wait()

    assert name not in [item.name for item in client.list_deleted_secrets()]
    assert client.get_secret(name).value == "to-delete"

    poller2 = client.begin_delete_secret(name)
    poller2.wait()
    client.purge_deleted_secret(name)
    with pytest.raises(ResourceNotFoundError):
        client.get_deleted_secret(name)
    with pytest.raises(ResourceNotFoundError):
        client.get_secret(name)


def test_errors_not_found_and_conflict(client):
    name = unique("missing")
    with pytest.raises(ResourceNotFoundError) as exc_info:
        client.get_secret(name)
    assert exc_info.value.status_code == 404
    assert "SecretNotFound" in str(exc_info.value)

    with pytest.raises(ResourceNotFoundError):
        client.get_deleted_secret(name)
    with pytest.raises(ResourceNotFoundError):
        list(client.list_properties_of_secret_versions(name))
    with pytest.raises(ResourceNotFoundError):
        client.begin_delete_secret(name)
    with pytest.raises(ResourceNotFoundError):
        client.purge_deleted_secret(name)
    with pytest.raises(ResourceNotFoundError):
        client.begin_recover_deleted_secret(name)

    with pytest.raises(ResourceNotFoundError):
        client.get_secret(name, "0" * 32)

    existing = unique("conflict")
    client.set_secret(existing, "value")
    backup = client.backup_secret(existing)
    with pytest.raises(ResourceExistsError) as exc_info:
        client.restore_secret_backup(backup)
    assert exc_info.value.status_code == 409


def test_disabled_expired_and_not_before_errors(client):
    disabled = unique("disabled")
    client.set_secret(disabled, "x", enabled=False)
    with pytest.raises(HttpResponseError) as exc_info:
        client.get_secret(disabled)
    assert exc_info.value.status_code == 403
    assert exc_info.value.model.error.code == "SecretDisabled"

    now = datetime.now(timezone.utc)
    expired = unique("expired")
    client.set_secret(expired, "x", expires_on=now - timedelta(seconds=10))
    with pytest.raises(HttpResponseError) as exc_info:
        client.get_secret(expired)
    assert exc_info.value.status_code == 403
    assert exc_info.value.model.error.code == "SecretExpired"

    future = unique("future")
    client.set_secret(future, "x", not_before=now + timedelta(minutes=10))
    with pytest.raises(HttpResponseError) as exc_info:
        client.get_secret(future)
    assert exc_info.value.status_code == 403
    assert exc_info.value.model.error.code == "SecretNotActive"

    # Timestamp round-trip through attributes.
    live = unique("window")
    created = client.set_secret(
        live,
        "x",
        not_before=now - timedelta(minutes=1),
        expires_on=now + timedelta(minutes=10),
    )
    assert created.properties.not_before is not None
    assert created.properties.expires_on is not None
    assert created.properties.not_before < created.properties.expires_on


def test_backup_and_restore_all_versions(client):
    name = unique("backup")
    client.set_secret(name, "one", tags={"v": "1"}, content_type="text/plain")
    client.set_secret(name, "two", tags={"v": "2"})
    versions_before = {
        p.version: p.tags for p in client.list_properties_of_secret_versions(name)
    }
    backup = client.backup_secret(name)
    assert isinstance(backup, bytes) and len(backup) > 0

    poller = client.begin_delete_secret(name)
    poller.wait()
    client.purge_deleted_secret(name)

    restored = client.restore_secret_backup(backup)
    assert restored.name == name
    assert restored.tags == {"v": "2"}
    assert client.get_secret(name).value == "two"
    versions_after = {
        p.version: p.tags for p in client.list_properties_of_secret_versions(name)
    }
    assert versions_after == versions_before


def test_https_client_still_works_with_default_challenge_resource(vault_url, credential):
    with SecretClient(
        vault_url=vault_url,
        credential=credential,
        connection_verify=False,
        verify_challenge_resource=True,
    ) as strict_client:
        name = unique("strict")
        strict_client.set_secret(name, "ok")
        assert strict_client.get_secret(name).value == "ok"


def test_trusted_local_certificate(vault_url, credential):
    cert_path = Path(__file__).resolve().parents[1] / ".runtime" / "cert.pem"
    cert_path = Path(os.getenv("TEST_KEYVAULT_CERT", cert_path))
    assert cert_path.is_file()
    with SecretClient(
        vault_url=vault_url,
        credential=credential,
        connection_verify=str(cert_path),
        verify_challenge_resource=True,
    ) as trusted_client:
        name = unique("trusted-cert")
        trusted_client.set_secret(name, "trusted-value", tags={"tls": "verified"})
        fetched = trusted_client.get_secret(name)
        assert fetched.value == "trusted-value"
        assert fetched.properties.tags == {"tls": "verified"}

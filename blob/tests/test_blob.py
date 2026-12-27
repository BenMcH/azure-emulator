import os
import socket
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
)
from azure.storage.blob import (
    BlobBlock,
    BlobPrefix,
    BlobServiceClient,
    ContentSettings,
    BlobClient,
    ContainerClient,
)
from azure.storage.filedatalake import (
    DataLakeDirectoryClient,
    DataLakeFileClient,
    DataLakeServiceClient,
    ContentSettings as DataLakeContentSettings,
)

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT = "devstoreaccount1"
ACCOUNT2 = "devstoreaccount2"
KEY = "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_port(port: int, proc: subprocess.Popen, log_path: Path) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"blob server exited early:\n{log_path.read_text()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"blob server did not listen on port {port}\n{log_path.read_text()}")


@pytest.fixture(scope="session")
def blob_endpoint(tmp_path_factory):
    if port := os.getenv("TEST_BLOB_PORT"):
        yield f"http://127.0.0.1:{int(port)}/{ACCOUNT}"
        return
    port = free_port()
    log_path = tmp_path_factory.mktemp("blob") / "server.log"
    env = os.environ.copy()
    env["BLOB_PORT"] = str(port)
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
        yield f"http://127.0.0.1:{port}/{ACCOUNT}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        log.close()


def make_service(endpoint: str, account: str = ACCOUNT):
    account_root = endpoint.rsplit("/", 1)[0]
    conn = (
        f"DefaultEndpointsProtocol=http;AccountName={account};AccountKey={KEY};"
        f"BlobEndpoint={account_root}/{account};"
        f"DataLakeEndpoint={account_root}/{account};"
    )
    return BlobServiceClient.from_connection_string(conn)


def make_dl_service(endpoint: str, account: str = ACCOUNT):
    account_root = endpoint.rsplit("/", 1)[0]
    return DataLakeServiceClient(account_url=f"{account_root}/{account}", credential=KEY)


@pytest.fixture(scope="session")
def service(blob_endpoint):
    return make_service(blob_endpoint)


@pytest.fixture(scope="session")
def other_service(blob_endpoint):
    return make_service(blob_endpoint, ACCOUNT2)


@pytest.fixture(scope="session")
def dl_service(blob_endpoint):
    return make_dl_service(blob_endpoint)


@pytest.fixture
def name() -> str:
    return "t" + uuid.uuid4().hex[:12]


def test_containers_crud_metadata_and_isolation(service, other_service, name):
    c = service.create_container(name, metadata={"Owner": "alice", "env": "test"})
    assert c.exists()
    got = service.get_container_client(name)
    props = got.get_container_properties()
    assert props.metadata == {"owner": "alice", "env": "test"} or props.metadata == {"Owner": "alice", "env": "test"}
    assert props.etag
    assert props.last_modified is not None

    with pytest.raises(ResourceExistsError):
        service.create_container(name)

    names = [x.name for x in service.list_containers(name_starts_with=name)]
    assert names == [name]
    listed = [x for x in service.list_containers(name_starts_with=name, include_metadata=True)]
    assert listed[0].metadata.get("env") == "test"

    got.set_container_metadata({"k": "v"})
    assert got.get_container_properties().metadata == {"k": "v"}

    # Account isolation
    assert not other_service.get_container_client(name).exists()
    other_service.create_container(name)
    assert other_service.get_container_client(name).exists()

    got.delete_container()
    assert not got.exists()
    assert other_service.get_container_client(name).exists()


def test_blob_roundtrip_properties_metadata_and_delete(service, name):
    cc = service.create_container(name)
    bc = cc.get_blob_client("dir/hello.txt")
    data = b"hello world\x00\x01\xff"
    bc.upload_blob(data, metadata={"author": "bob", "kind": "greeting"}, content_settings=ContentSettings(content_type="text/plain", content_language="en", cache_control="no-cache", content_encoding="identity", content_disposition="inline"))
    assert bc.exists()
    assert bc.download_blob().readall() == data
    props = bc.get_blob_properties()
    assert props.size == len(data)
    assert props.content_settings.content_type == "text/plain"
    assert props.content_settings.content_language == "en"
    assert props.content_settings.cache_control == "no-cache"
    assert props.content_settings.content_disposition == "inline"
    assert props.metadata == {"author": "bob", "kind": "greeting"}
    assert props.etag

    bc.set_blob_metadata({"author": "carol"})
    assert bc.get_blob_properties().metadata == {"author": "carol"}
    bc.set_http_headers(ContentSettings(content_type="application/json", cache_control="max-age=5"))
    p2 = bc.get_blob_properties()
    assert p2.content_settings.content_type == "application/json"
    assert p2.content_settings.cache_control == "max-age=5"

    # Overwrite
    bc.upload_blob(b"replaced", overwrite=True)
    assert bc.download_blob().readall() == b"replaced"

    bc.delete_blob()
    assert not bc.exists()
    with pytest.raises(ResourceNotFoundError):
        bc.download_blob().readall()


def test_unicode_blob_and_large_blob(service, name):
    cc = service.create_container(name)
    blob_name = "folder/ü 日本語 😀.bin"
    data = os.urandom(300_000)
    bc = cc.get_blob_client(blob_name)
    bc.upload_blob(data)
    assert bc.download_blob().readall() == data
    listed = [b.name for b in cc.list_blobs()]
    assert blob_name in listed


def test_listing_prefix_delimiter_and_pagination(service, name):
    cc = service.create_container(name)
    for blob_name in ["a.txt", "b.txt", "dir/one.txt", "dir/two.txt", "dir/sub/three.txt", "other/four.txt"]:
        cc.upload_blob(blob_name, blob_name.encode(), metadata={"n": blob_name})
    flat = list(cc.list_blobs(name_starts_with="dir/"))
    assert sorted(b.name for b in flat) == ["dir/one.txt", "dir/sub/three.txt", "dir/two.txt"]
    with_meta = list(cc.list_blobs(name_starts_with="dir/one", include=["metadata"]))
    assert with_meta[0].metadata == {"n": "dir/one.txt"}

    walker = cc.walk_blobs(name_starts_with="", delimiter="/")
    prefixes = []
    blobs = []
    for item in walker:
        if isinstance(item, BlobPrefix):
            prefixes.append(item.name)
        else:
            blobs.append(item.name)
    assert sorted(prefixes) == ["dir/", "other/"]
    assert sorted(blobs) == ["a.txt", "b.txt"]

    paged = list(cc.list_blobs(results_per_page=2))
    assert sorted(b.name for b in paged) == sorted(["a.txt", "b.txt", "dir/one.txt", "dir/two.txt", "dir/sub/three.txt", "other/four.txt"])


def test_ranges(service, name):
    cc = service.create_container(name)
    bc = cc.get_blob_client("range.bin")
    bc.upload_blob(b"0123456789abcdef")
    assert bc.download_blob(offset=4, length=5).readall() == b"45678"
    assert bc.download_blob(offset=10).readall() == b"abcdef"
    with pytest.raises(HttpResponseError) as exc:
        bc.download_blob(offset=50, length=3).readall()
    assert exc.value.status_code == 416


def test_blocks_stage_commit_and_list(service, name):
    cc = service.create_container(name)
    bc = cc.get_blob_client("blocked.bin")
    b1 = b"A" * 10
    b2 = b"B" * 20
    id1 = "block-one"
    id2 = "block-two"
    bc.stage_block(id1, b1)
    bc.stage_block(id2, b2)
    bc.commit_block_list([BlobBlock(block_id=id1), BlobBlock(block_id=id2)], metadata={"m": "1"})
    assert bc.download_blob().readall() == b1 + b2
    assert bc.get_blob_properties().metadata == {"m": "1"}
    committed, uncommitted = bc.get_block_list("committed")
    assert [b.id for b in committed] == [id1, id2]
    assert uncommitted == []
    bc.stage_block("extra", b"CCC")
    _, unc = bc.get_block_list("uncommitted")
    assert [b.id for b in unc] == ["extra"]
    # commit using latest and committed
    bc.commit_block_list([BlobBlock(block_id="extra"), BlobBlock(block_id=id1)], metadata={})
    assert bc.download_blob().readall() == b"CCC" + b1


def test_append_blob(service, name):
    cc = service.create_container(name)
    bc = cc.get_blob_client("log.txt")
    bc.create_append_blob()
    bc.append_block(b"line1\n")
    bc.append_block(b"line2\n")
    assert bc.download_blob().readall() == b"line1\nline2\n"


def test_conditions_etag(service, name):
    cc = service.create_container(name)
    bc = cc.get_blob_client("cond.txt")
    bc.upload_blob(b"one")
    etag = bc.get_blob_properties().etag
    bc.upload_blob(b"two", overwrite=True, etag=etag, match_condition=MatchConditions.IfNotModified)
    new_etag = bc.get_blob_properties().etag
    assert new_etag != etag
    with pytest.raises(ResourceModifiedError):
        bc.upload_blob(b"three", overwrite=True, etag=etag, match_condition=MatchConditions.IfNotModified)
    with pytest.raises(ResourceModifiedError):
        bc.download_blob(etag=etag, match_condition=MatchConditions.IfNotModified).readall()
    assert bc.download_blob(etag=new_etag, match_condition=MatchConditions.IfNotModified).readall() == b"two"
    with pytest.raises(ResourceModifiedError):
        bc.delete_blob(etag=etag, match_condition=MatchConditions.IfNotModified)
    bc.delete_blob(etag=new_etag, match_condition=MatchConditions.IfNotModified)


def test_tags(service, name):
    cc = service.create_container(name)
    bc = cc.get_blob_client("tagged.txt")
    bc.upload_blob(b"tag", tags={"env": "prod", "team": "core"})
    assert bc.get_blob_tags() == {"env": "prod", "team": "core"}
    bc.set_blob_tags({"env": "dev"})
    assert bc.get_blob_tags() == {"env": "dev"}


def test_datalake_filesystem_file_upload_append_and_list(dl_service, name):
    fs = dl_service.create_file_system(name)
    assert fs.exists()
    assert name in [x.name for x in dl_service.list_file_systems(name_starts_with=name)]

    d = fs.get_directory_client("folder")
    d.create_directory(metadata={"dir": "yes"})
    f = d.create_file("data.txt", metadata={"owner": "test"})
    f.upload_data(b"hello ", overwrite=True, metadata={"owner": "test"}, content_settings=DataLakeContentSettings(content_type="text/plain"))
    # overwrite creates new empty file, then upload content
    assert f.download_file().readall() == b"hello "
    props = f.get_file_properties()
    assert props.size == 6
    assert props.metadata == {"owner": "test"}
    assert props.content_settings.content_type == "text/plain"

    f.append_data(b"world", offset=6)
    f.flush_data(11)
    assert f.download_file().readall() == b"hello world"

    dir_props = d.get_directory_properties()
    assert dir_props.metadata == {"dir": "yes"}

    paths = list(fs.get_paths())
    names = {p.name: p.is_directory for p in paths}
    assert names.get("folder") is True
    assert names.get("folder/data.txt") is False

    recursive = list(fs.get_paths(recursive=True))
    assert {p.name for p in recursive} == {"folder", "folder/data.txt"}
    data_path = next(p for p in recursive if p.name == "folder/data.txt")
    assert data_path.content_length == 11
    assert data_path.etag
    assert data_path.last_modified is not None
    assert data_path.permissions
    dir_path = next(p for p in recursive if p.name == "folder")
    assert dir_path.is_directory is True


def test_datalake_rename_acl_delete(dl_service, name):
    fs = dl_service.create_file_system(name)
    d = fs.get_directory_client("src")
    d.create_directory()
    f = d.create_file("a.txt")
    f.upload_data(b"content", overwrite=True)
    new_f = f.rename_file(f"{name}/src/renamed.txt")
    assert new_f.download_file().readall() == b"content"
    with pytest.raises(ResourceNotFoundError):
        f.download_file().readall()

    f2 = d.create_file("b.txt")
    f2.upload_data(b"b", overwrite=True)
    f2.set_access_control(owner="alice", group="devs", permissions="rw-r-----", acl="user:alice:rw-,group:devs:r--")
    ac = f2.get_access_control()
    assert ac["owner"] == "alice"
    assert ac["group"] == "devs"
    assert "alice" in ac["acl"]

    new_dir = d.rename_directory(f"{name}/dst")
    assert new_dir.exists()
    assert new_dir.get_file_client("renamed.txt").download_file().readall() == b"content"

    new_dir.delete_directory()
    paths = list(fs.get_paths(recursive=True))
    assert all(not p.name.startswith("dst") for p in paths)
    fs.delete_file_system()
    assert not fs.exists()


def test_list_containers_pagination_and_blob_tags_in_listing(service, name):
    base = name
    for suffix in ["a", "b", "c"]:
        service.create_container(f"{base}{suffix}")
    found = [c.name for c in service.list_containers(name_starts_with=base, results_per_page=1)]
    assert sorted(found) == [f"{base}a", f"{base}b", f"{base}c"]

    cc = service.create_container(name + "tags")
    cc.upload_blob("x.txt", b"x", tags={"a": "1"})
    listed = list(cc.list_blobs(include=["tags"]))
    assert listed[0].tags == {"a": "1"}


def test_blob_conditional_reads_and_properties_304(service, name):
    cc = service.create_container(name)
    bc = cc.get_blob_client("b.txt")
    bc.upload_blob(b"hello")
    props = bc.get_blob_properties()
    # If-None-Match matching on GET yields 304.
    with pytest.raises(HttpResponseError) as exc:
        bc.download_blob(etag=props.etag, match_condition=MatchConditions.IfModified).readall()
    assert exc.value.status_code == 304
    # If-Modified-Since with the reported timestamp also yields 304.
    with pytest.raises(HttpResponseError) as exc2:
        bc.download_blob(if_modified_since=props.last_modified).readall()
    assert exc2.value.status_code == 304


def test_datalake_list_paths_nonrecursive_and_upload_default(service, dl_service, name):
    fs = dl_service.create_file_system(name)
    f = fs.get_file_client("root.txt")
    # default overwrite=False on a new path should create it.
    f.upload_data(b"root data")
    assert f.download_file().readall() == b"root data"
    # Nested path creates parent directories implicitly.
    nested = fs.get_file_client("a/b/deep.txt")
    nested.upload_data(b"deep", overwrite=True)
    paths = list(fs.get_paths(recursive=True))
    names = {p.name: p.is_directory for p in paths}
    assert names.get("a") is True
    assert names.get("a/b") is True
    assert names.get("a/b/deep.txt") is False
    assert names.get("root.txt") is False

    top = list(fs.get_paths(recursive=False))
    top_names = {p.name: p.is_directory for p in top}
    assert top_names.get("root.txt") is False
    assert top_names.get("a") is True
    assert "a/b" not in top_names

    sub = list(fs.get_paths(path="a", recursive=False))
    sub_names = {p.name: p.is_directory for p in sub}
    assert sub_names == {"a/b": True}

    paged = list(fs.get_paths(recursive=True, max_results=1))
    assert {p.name for p in paged} == {"a", "a/b", "a/b/deep.txt", "root.txt"}


def test_datalake_acl_recursive(dl_service, name):
    fs = dl_service.create_file_system(name)
    d = fs.get_directory_client("acl")
    d.create_directory()
    f = d.create_file("child.txt")
    f.upload_data(b"x", overwrite=True)
    acl = "user::rwx,group::r-x,other::---"
    result = d.set_access_control_recursive(acl=acl)
    assert result["counters"]["directories_successful"] >= 1
    assert result["counters"]["files_successful"] >= 1
    assert result["counters"]["failure_count"] == 0
    assert f.get_access_control()["acl"] == acl


def test_datalake_metadata_headers_tags_and_filesystem_metadata(dl_service, name):
    fs = dl_service.create_file_system(name, metadata={"fs": "meta"})
    assert fs.get_file_system_properties().metadata == {"fs": "meta"}
    fs.set_file_system_metadata({"fs": "updated"})
    assert fs.get_file_system_properties().metadata == {"fs": "updated"}

    d = fs.get_directory_client("dir")
    d.create_directory(metadata={"d": "1"})
    assert d.get_directory_properties().metadata == {"d": "1"}
    d.set_metadata({"d": "2"})
    assert d.get_directory_properties().metadata == {"d": "2"}
    d.set_http_headers(DataLakeContentSettings(content_type="text/custom"))

    f = d.create_file("f.txt")
    f.upload_data(b"0123456789", overwrite=True, chunk_size=3)
    assert f.download_file().readall() == b"0123456789"
    f.set_metadata({"file": "meta"})
    assert f.get_file_properties().metadata == {"file": "meta"}
    f.set_http_headers(DataLakeContentSettings(content_type="application/json", content_language="fr"))
    p = f.get_file_properties()
    assert p.content_settings.content_type == "application/json"
    assert p.content_settings.content_language == "fr"
    f.set_tags({"tag": "value"})
    assert f.get_tags() == {"tag": "value"}
    assert f.download_file().readall() == b"0123456789"


def test_empty_blob_metadata_clear_content_md5_and_missing_errors(service, name):
    import base64, hashlib

    cc = service.create_container(name)
    bc = cc.get_blob_client("empty.bin")
    md5 = base64.b64encode(hashlib.md5(b"").digest()).decode()
    bc.upload_blob(b"", metadata={"a": "b"}, content_settings=ContentSettings(content_md5=base64.b64decode(md5), content_type="application/octet-stream"))
    assert bc.download_blob().readall() == b""
    props = bc.get_blob_properties()
    assert props.size == 0
    assert props.content_settings.content_type == "application/octet-stream"
    assert props.content_settings.content_md5 == base64.b64decode(md5)
    assert props.metadata == {"a": "b"}
    bc.set_blob_metadata({})
    assert bc.get_blob_properties().metadata == {} or bc.get_blob_properties().metadata is None

    missing = cc.get_blob_client("does-not-exist")
    with pytest.raises(ResourceNotFoundError):
        missing.get_blob_properties()
    with pytest.raises(ResourceNotFoundError):
        missing.delete_blob()
    with pytest.raises(ResourceNotFoundError):
        service.get_container_client("missing-" + name).get_container_properties()
    with pytest.raises(ResourceNotFoundError):
        service.get_container_client("missing-" + name).delete_container()
    with pytest.raises(ResourceNotFoundError):
        service.delete_container(name + "-missing")


def test_blocks_special_chars_and_all_listing(service, name):
    cc = service.create_container(name)
    bc = cc.get_blob_client("blocks2.bin")
    bc.stage_block("a+/=b", b"one")
    bc.stage_block("second", b"two")
    bc.commit_block_list([BlobBlock(block_id="a+/=b"), BlobBlock(block_id="second")])
    assert bc.download_blob().readall() == b"onetwo"
    committed, uncommitted = bc.get_block_list("all")
    assert [b.id for b in committed] == ["a+/=b", "second"]
    assert uncommitted == []

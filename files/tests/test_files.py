import base64
import os
import socket
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceNotFoundError,
)
from azure.storage.fileshare import ContentSettings, ShareServiceClient

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_port(port: int, proc: subprocess.Popen, log_path: Path) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"files server exited early:\n{log_path.read_text()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"files server did not listen on port {port}\n{log_path.read_text()}")


@pytest.fixture(scope="session")
def files_server(tmp_path_factory):
    if port := os.getenv("TEST_FILES_PORT"):
        yield f"http://127.0.0.1:{int(port)}"
        return
    port = free_port()
    log_path = tmp_path_factory.mktemp("files") / "server.log"
    env = os.environ.copy()
    env["FILES_HOST"] = "127.0.0.1"
    env["FILES_PORT"] = str(port)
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


def account_name() -> str:
    return "acct" + uuid.uuid4().hex[:12]


def share_name(prefix: str = "share") -> str:
    return prefix + uuid.uuid4().hex[:10]


def service_client(files_server: str, account: str) -> ShareServiceClient:
    key = base64.b64encode(b"local-test-key").decode()
    return ShareServiceClient(f"{files_server}/{account}", credential=key)


@pytest.fixture
def service(files_server):
    return service_client(files_server, account_name())


@pytest.fixture
def share(service):
    return service.create_share(share_name())


def test_share_crud_metadata_quota_listing_and_account_isolation(files_server, service):
    name = share_name("alpha")
    created = service.create_share(name, metadata={"Owner": "Alice", "team": "storage"}, quota=7)
    assert created.share_name == name

    with pytest.raises(ResourceExistsError):
        service.create_share(name)

    props = created.get_share_properties()
    assert props.name == name
    assert props.quota == 7
    assert props.metadata == {"Owner": "Alice", "team": "storage"}
    assert props.etag
    assert props.last_modified is not None

    created.set_share_metadata({"env": "test", "owner": "Bob"})
    assert created.get_share_properties().metadata == {"env": "test", "owner": "Bob"}

    created.set_share_quota(12)
    assert created.get_share_properties().quota == 12
    created.set_share_properties(access_tier="Hot")
    props = created.get_share_properties()
    assert props.quota == 12
    assert props.access_tier == "Hot"

    # The same path on another account is a completely separate namespace.
    other = service_client(files_server, account_name())
    assert list(other.list_shares()) == []
    with pytest.raises(ResourceNotFoundError):
        other.get_share_client(name).get_share_properties()
    with pytest.raises(ResourceNotFoundError):
        other.delete_share(name)

    names = [s.name for s in service.list_shares(name_starts_with="alpha", include_metadata=True)]
    assert names == [name]
    listed = next(service.list_shares(name_starts_with="alpha", include_metadata=True))
    assert listed.metadata == {"env": "test", "owner": "Bob"}
    assert listed.quota == 12

    created.delete_share()
    with pytest.raises(ResourceNotFoundError):
        created.get_share_properties()
    with pytest.raises(ResourceNotFoundError):
        created.delete_share()


def test_share_listing_prefix_and_pagination(service):
    prefix = "pg" + uuid.uuid4().hex[:6]
    made = sorted(prefix + c for c in ("a", "b", "c", "d", "e"))
    for name in made:
        service.create_share(name, metadata={"name": name})
    all_names = sorted(s.name for s in service.list_shares(name_starts_with=prefix))
    assert all_names == made
    paged = sorted(s.name for s in service.list_shares(name_starts_with=prefix, results_per_page=2))
    assert paged == made
    filtered = [s.name for s in service.list_shares(name_starts_with=prefix + "c")]
    assert filtered == [prefix + "c"]


def test_directory_crud_nested_metadata_and_errors(share):
    root = share.get_directory_client()
    assert list(root.list_directories_and_files()) == []

    d1 = share.get_directory_client("d1")
    d1.create_directory(metadata={"level": "one", "Owner": "Alice"})
    props = d1.get_directory_properties()
    assert props.metadata == {"level": "one", "Owner": "Alice"}
    assert props.etag
    assert props.is_directory is True
    d1.set_directory_metadata({"level": "updated"})
    assert d1.get_directory_properties().metadata == {"level": "updated"}

    # Directory paths use an encoded slash in the wire path; the nested client
    # must address the same directory as get_directory_client("d1/sub").
    sub = d1.get_subdirectory_client("sub")
    sub.create_directory(metadata={"level": "two"})
    nested = share.get_directory_client("d1/sub")
    assert nested.get_directory_properties().metadata == {"level": "two"}
    assert nested.get_directory_properties().etag == sub.get_directory_properties().etag

    with pytest.raises(ResourceExistsError):
        d1.create_directory()
    with pytest.raises(ResourceNotFoundError):
        share.get_directory_client("missing").get_directory_properties()
    with pytest.raises(HttpResponseError) as exc:
        share.get_directory_client("missing/child").create_directory()
    assert exc.value.status_code == 404
    assert exc.value.error_code == "ParentNotFound"

    root_items = list(root.list_directories_and_files())
    assert [(i.name, i.is_directory) for i in root_items] == [("d1", True)]
    d1_items = list(d1.list_directories_and_files())
    assert [(i.name, i.is_directory) for i in d1_items] == [("sub", True)]

    sub.get_file_client("inside.txt").create_file(1)
    with pytest.raises(HttpResponseError) as exc:
        d1.delete_directory()
    assert exc.value.status_code == 409
    assert exc.value.error_code == "DirectoryNotEmpty"
    sub.get_file_client("inside.txt").delete_file()
    sub.delete_directory()
    d1.delete_directory()
    with pytest.raises(ResourceNotFoundError):
        d1.delete_directory()


def test_directory_listing_prefix_pagination_and_special_names(share):
    d = share.get_directory_client("listing")
    d.create_directory()
    for name in ("b.txt", "a.txt", "c.txt", "folder1", "folder2"):
        if name.startswith("folder"):
            d.get_subdirectory_client(name).create_directory()
        else:
            d.get_file_client(name).create_file(3)

    items = list(d.list_directories_and_files())
    assert {i.name for i in items} == {"a.txt", "b.txt", "c.txt", "folder1", "folder2"}
    assert sorted(i.name for i in items if i.is_directory) == ["folder1", "folder2"]
    assert sorted(i.name for i in items if not i.is_directory) == ["a.txt", "b.txt", "c.txt"]
    assert all(i.size == 3 for i in items if not i.is_directory)

    assert [i.name for i in d.list_directories_and_files(name_starts_with="a")] == ["a.txt"]
    assert sorted(i.name for i in d.list_directories_and_files(results_per_page=2)) == sorted(
        i.name for i in items
    )

    special = d.get_file_client("spaced name ü.txt")
    special.create_file(4)
    special.upload_range(b"data", 0, 4)
    assert special.download_file().readall() == b"data"
    assert any(i.name == "spaced name ü.txt" for i in d.list_directories_and_files())
    assert list(share.list_directories_and_files("listing", name_starts_with="spaced"))[0].size == 4


def test_share_root_listing_through_share_client(share):
    share.get_directory_client("docs").create_directory()
    share.get_directory_client("docs").get_file_client("a.txt").create_file(2)
    root_items = list(share.list_directories_and_files())
    assert [(i.name, i.is_directory) for i in root_items] == [("docs", True)]
    docs_items = list(share.list_directories_and_files("docs"))
    assert [(i.name, i.is_directory, i.size) for i in docs_items] == [("a.txt", False, 2)]


def test_file_create_ranges_download_metadata_and_headers(share):
    d = share.get_directory_client("files")
    d.create_directory()
    f = d.get_file_client("hello.txt")
    f.create_file(
        11,
        content_settings=ContentSettings(
            content_type="text/plain",
            content_language="en",
            content_encoding="utf-8",
            content_disposition="inline",
            cache_control="no-cache",
        ),
        metadata={"Owner": "Alice", "kind": "greeting"},
    )
    props = f.get_file_properties()
    assert props.size == 11
    assert props.content_length == 11
    assert props.metadata == {"Owner": "Alice", "kind": "greeting"}
    assert props.content_settings.content_type == "text/plain"
    assert props.content_settings.content_language == "en"
    assert props.content_settings.content_encoding == "utf-8"
    assert props.content_settings.content_disposition == "inline"
    assert props.content_settings.cache_control == "no-cache"
    assert props.etag

    f.upload_range(b"hello", 0, 5)
    f.upload_range(b" world", 5, 6)
    assert [(r.start, r.end) for r in f.list_ranges()] == [(0, 10)]
    r = f.download_file()
    assert r.readall() == b"hello world"
    assert r.properties.size == 11
    assert r.properties.content_range.endswith("/11")

    part = f.download_file(offset=2, length=5)
    assert part.readall() == b"llo w"
    assert [(r.start, r.end) for r in f.list_ranges(offset=4, length=3)] == [(4, 6)]

    f.set_http_headers(ContentSettings(content_type="application/json", cache_control="max-age=60"))
    props = f.get_file_properties()
    assert props.content_settings.content_type == "application/json"
    assert props.content_settings.cache_control == "max-age=60"
    assert props.content_settings.content_language is None

    f.set_file_metadata({"rev": "2"})
    props = f.get_file_properties()
    assert props.metadata == {"rev": "2"}
    assert props.content_settings.content_type == "application/json"

    # create_file replaces an existing file, resetting content, ranges and metadata.
    f.create_file(3)
    assert f.get_file_properties().size == 3
    assert f.get_file_properties().metadata == {}
    assert f.download_file().readall() == b"\x00\x00\x00"
    assert [(r.start, r.end) for r in f.list_ranges()] == []

    f.delete_file()
    with pytest.raises(ResourceNotFoundError):
        f.get_file_properties()
    with pytest.raises(ResourceNotFoundError):
        f.download_file().readall()



def test_file_resize_and_http_header_clearing(share):
    f = share.get_file_client("resize.bin")
    f.create_file(10, content_settings=ContentSettings(content_type="text/plain", content_encoding="utf-8"))
    f.upload_range(b"0123456789", 0, 10)
    f.resize_file(20)
    assert f.get_file_properties().size == 20
    assert f.download_file().readall() == b"0123456789" + b"\x00" * 10
    f.resize_file(5)
    assert f.get_file_properties().size == 5
    assert f.download_file().readall() == b"01234"
    assert [(r.start, r.end) for r in f.list_ranges()] == [(0, 4)]

    # Setting any Content-* HTTP property clears the other omitted properties.
    f.set_http_headers(ContentSettings(content_type="application/json"))
    cs = f.get_file_properties().content_settings
    assert cs.content_type == "application/json"
    assert cs.content_encoding is None
    assert cs.content_language is None
    assert cs.content_disposition is None
    assert cs.cache_control is None

def test_file_multipart_upload_and_chunked_download(share):
    share.get_directory_client("big").create_directory()
    f = share.get_directory_client("big").get_file_client("data.bin")
    data = (bytes(range(256)) * 20500) + b"tail"  # > 5 MiB, crosses the SDK 4 MiB chunk size
    f.upload_file(data)
    props = f.get_file_properties()
    assert props.size == len(data)
    assert f.download_file().readall() == data
    assert b"".join(f.download_file().chunks()) == data
    ranges = list(f.list_ranges())
    assert [(r.start, r.end) for r in ranges] == [(0, len(data) - 1)]


def test_empty_file_and_zero_ranges(share):
    f = share.get_file_client("empty.bin")
    f.create_file(0)
    assert f.get_file_properties().size == 0
    assert f.download_file().readall() == b""
    assert [(r.start, r.end) for r in f.list_ranges()] == []
    with pytest.raises(HttpResponseError) as exc:
        f.download_file(offset=0, length=1).readall()
    assert exc.value.status_code == 416


def test_clear_range_and_invalid_ranges(share):
    f = share.get_file_client("ranges.bin")
    f.create_file(2048)
    f.upload_range(b"a" * 1024, 0, 1024)
    assert [(r.start, r.end) for r in f.list_ranges()] == [(0, 1023)]
    f.clear_range(512, 512)
    assert [(r.start, r.end) for r in f.list_ranges()] == [(0, 511)]
    with pytest.raises(HttpResponseError) as exc:
        f.download_file(offset=4096, length=1).readall()
    assert exc.value.status_code == 416
    assert exc.value.error_code.value == "InvalidRange"
    with pytest.raises(HttpResponseError) as exc:
        f.upload_range(b"x" * 10, 4096, 10)
    assert exc.value.status_code == 416


def test_file_errors_and_directory_conflicts(share):
    d = share.get_directory_client("errs")
    d.create_directory()
    with pytest.raises(ResourceExistsError):
        d.create_directory()

    f = d.get_file_client("missing.txt")
    with pytest.raises(ResourceNotFoundError):
        f.get_file_properties()
    with pytest.raises(ResourceNotFoundError):
        f.download_file().readall()
    with pytest.raises(ResourceNotFoundError):
        f.delete_file()
    with pytest.raises(ResourceNotFoundError):
        d.delete_file("missing.txt")

    # A file cannot be created where a directory exists and vice versa.
    d.get_subdirectory_client("nested").create_directory()
    with pytest.raises(HttpResponseError) as exc:
        d.get_file_client("nested").create_file(1)
    assert exc.value.status_code == 409

    d.get_file_client("plain").create_file(1)
    with pytest.raises(HttpResponseError) as exc:
        d.get_subdirectory_client("plain").create_directory()
    assert exc.value.status_code == 409

    with pytest.raises(ResourceNotFoundError):
        share.get_file_client("no-such-dir/file.txt").get_file_properties()


def test_service_properties_and_snapshot_basic(share, service):
    props = service.get_service_properties()
    assert set(props) == {"hour_metrics", "minute_metrics", "cors", "protocol"}
    service.set_service_properties()
    assert service.get_service_properties()["cors"] == []
    snap = share.create_snapshot()
    assert snap["snapshot"]
    assert share.get_share_properties().etag
    assert share.get_share_stats() >= 0

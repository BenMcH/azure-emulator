# Blob Storage and Data Lake Gen2

Both Python clients use the same HTTP endpoint and in-memory data. The first
path segment selects the account. Set `BLOB_HOST` and `BLOB_PORT` to override
the default listener. Install the SDKs with `make setup` at the repository root.

```python
from azure.storage.blob import BlobServiceClient
from azure.storage.filedatalake import DataLakeServiceClient

url = "http://127.0.0.1:10000/devstoreaccount1"
key = "bG9jYWw="  # disposable local test key
with BlobServiceClient(url, credential=key) as blobs:
    container = blobs.create_container("example")
    container.upload_blob("hello.txt", b"hello")

with DataLakeServiceClient(url, credential=key) as lake:
    fs = lake.get_file_system_client("example")
    assert fs.get_file_client("hello.txt").download_file().readall() == b"hello"
    fs.delete_file_system()
```

Run `make test-blob` for the [SDK tests](tests/test_blob.py). Coverage includes
block uploads, append and page blobs, ranged reads, conditional requests,
metadata, tags, directory operations, rename and ACL operations. Treat ACLs
as test data. Use only disposable credentials and keep the endpoint local.

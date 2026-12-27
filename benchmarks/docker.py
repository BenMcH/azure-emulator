"""Time local Docker launches and validated Cosmos SDK point reads."""
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from urllib.request import urlopen

from azure.cosmos import CosmosClient, PartitionKey


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


count = int(os.getenv("BENCH_ITEMS", "1"))
if count < 1:
    raise ValueError("BENCH_ITEMS must be positive")
image = os.getenv("IMAGE", "azure-emulator:local")
print(f"Image size: {int(docker('image', 'inspect', image, '--format', '{{.Size}}')) / 1e6:.2f} MB")
starts = []
for iteration in range(5):
    start = time.perf_counter()
    container = docker("run", "--pull=never", "-d", "-p", "127.0.0.1::8081", image)
    try:
        port = docker("port", container, "8081").split(":")[-1]
        url = f"http://127.0.0.1:{port}"
        while True:
            try:
                with urlopen(url, timeout=1) as response:
                    response.read()
                break
            except OSError:
                if time.perf_counter() - start > 10:
                    raise
                time.sleep(0.005)
        starts.append((time.perf_counter() - start) * 1000)
        if iteration != 4:
            continue
        print(f"Docker cold start (5 launches): median {median(starts):.1f} ms, max {max(starts):.1f} ms")
        with CosmosClient(url, credential="bG9jYWw=") as client:
            db = client.create_database("bench")
            items = db.create_container("items", partition_key=PartitionKey(path="/tenant"))
            payload = "a" * 1024
            for index in range(count):
                items.create_item({"id": str(index + 1), "tenant": "a", "data": payload})
            print(f"Reading item {count} of {count}")

            def read(_):
                before = time.perf_counter()
                if items.read_item(str(count), partition_key="a")["data"] != payload:
                    raise ValueError("Unexpected document")
                return (time.perf_counter() - before) * 1000

            for workers in (1, 8):
                with ThreadPoolExecutor(workers) as pool:
                    list(pool.map(read, range(32)))
                    before = time.perf_counter()
                    samples = list(pool.map(read, range(1000)))
                    elapsed = time.perf_counter() - before
                print(f"Workers={workers}: {len(samples)/elapsed:.0f} reads/s, "
                      f"median {median(samples):.2f} ms, p95 {sorted(samples)[949]:.2f} ms")
    finally:
        docker("rm", "-f", container)

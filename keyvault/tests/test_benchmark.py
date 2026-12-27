import statistics
import time
import uuid


def test_quick_sdk_roundtrip_benchmark(client):
    name = f"bench-{uuid.uuid4().hex[:12]}"
    client.set_secret(name, "warmup")
    assert client.get_secret(name).value == "warmup"

    rounds = 30
    samples = []
    started = time.perf_counter()
    for i in range(rounds):
        round_started = time.perf_counter()
        client.set_secret(name, f"value-{i}")
        assert client.get_secret(name).value == f"value-{i}"
        samples.append(time.perf_counter() - round_started)
    elapsed = time.perf_counter() - started
    median_ms = statistics.median(samples) * 1000.0
    average_ms = (elapsed / rounds) * 1000.0
    print(
        f"\nquick SDK round trips: {rounds} set+get pairs in {elapsed:.3f}s "
        f"({rounds / elapsed:.1f} pairs/s, median {median_ms:.2f} ms, "
        f"average {average_ms:.2f} ms)"
    )
    assert average_ms < 500.0

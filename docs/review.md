# Runtime review

Scope covers the single-process emulator, SDK workflows, packaging and test
configuration through commit b0dbbb0. The compatibility target is local
integration testing with disposable state.

## Standards and performance

- Cosmos previously deep-copied every live item on each request while looking
  for expired records. The store now tracks the earliest expiry. A stale early
  deadline after replacement or deletion can trigger one extra scan. Metadata
  copies for writes exclude item bodies, and deletes preserve order without
  duplicating all remaining documents.
- Service Bus tracked scheduled work and TTL by rebuilding vectors on every
  poll cycle, including requests for unrelated services. The broker now tracks
  deadlines and allows the poller to sleep indefinitely without pending timers
  or AMQP clients. Active AMQP connections retain the 20 ms tick.
- AMQP parsing now copies only the current body. Closed connections are
  removed even if a protocol error left unsent bytes.
- Integration jobs have read-only repository access. The tag-only publish job
  receives the tested archive and runs without checking out application code.

## Spec and correctness

- Dead-lettered messages no longer disappear with the original message TTL.
  An expired session owner cannot renew a lease held by a different connection.
- AMQP disposition ranges now visit matching outstanding deliveries rather
  than iterating the numeric distance between the two supplied IDs.
- Cosmos timestamp formatting used a nonexistent Blood field in an unused
  helper. Full-workspace type checking now covers it.

## Local comparison

Use `BENCH_ITEMS=500 IMAGE=<image> .venv/bin/python benchmarks/docker.py`.
The same Linux host ran the previous local build and the optimized build once
each, with 500 documents and 1,000 validated point reads per worker setting.

| Metric | Before | After |
| --- | ---: | ---: |
| One worker, reads/s | 483 | 628 |
| One worker, p95 | 2.34 ms | 1.68 ms |
| Eight workers, reads/s | 674 | 693 |
| Eight workers, p95 | 19.69 ms | 20.29 ms |
| Docker startup median | 251.7 ms | 268.5 ms |

These are workload observations. The higher concurrency and startup results
do not establish a consistent improvement.

## Remaining work

HTTP endpoints close connections after each response. Safe reuse needs
request framing, bounded idle time and tests for fragmented and pipelined
requests across all protocols. Cosmos point lookups still scan a vector.
Service Bus settlement still searches outstanding deliveries for each matching
ID. Large batches and long-lived receivers warrant separate profiling.
The emulator still simulates authentication and is intended for isolated tests.

# Azure Service Bus emulator (Blood)

A small, fast, in-memory Azure Service Bus emulator implemented in
[Blood](https://blood-lang.org), speaking real AMQP 1.0 over TCP to the
official `azure-servicebus` Python SDK.

## Run

```bash
./run.sh            # listens on port 5672
./run.sh 15672      # or choose another port
SERVICEBUS_PORT=15672 ./run.sh
```

`run.sh` builds `build/azure-servicebus` with the Blood compiler when needed
and then `exec`s it. The binary has no native dependencies beyond libc; the
AMQP codec, broker and event loop are all Blood.

Connect with the Azure Service Bus SDK using a development connection string
(the emulator accepts any SharedAccessKeyName/Key value):

```python
from azure.servicebus import ServiceBusClient, ServiceBusMessage

CONN = (
    "Endpoint=sb://localhost:5672;"
    "SharedAccessKeyName=RootManageSharedAccessKey;"
    "SharedAccessKey=SAS_KEY_VALUE;"
    "UseDevelopmentEmulator=true;"
)

with ServiceBusClient.from_connection_string(CONN) as client:
    with client.get_queue_sender("orders") as sender:
        sender.send_messages(ServiceBusMessage("hello"))

    with client.get_queue_receiver("orders", max_wait_time=5) as receiver:
        for msg in receiver.receive_messages(max_wait_time=5):
            print(msg)
            receiver.complete_message(msg)
```

## Supported behavior

- **AMQP 1.0 transport**: SASL `ANONYMOUS`, AMQP connection/session/link
  lifecycle, CBS `$cbs` `put-token` authentication, `$management` request /
  response links, accept/reject/release/modified dispositions.
- **Queues**: send/receive, peek-lock with complete, abandon, dead-letter and
  lock renewal; receive-and-delete mode; peek without removing messages.
  Delivery counts are exposed on the message header and incremented on
  redelivery.
- **Peek-lock expiry**: locked messages expire after the lock duration and are
  redelivered with an incremented delivery count. `renew_message_lock` extends
  an active lock; settling or renewing an expired/lost lock returns the
  `com.microsoft:message-lock-lost` condition, which the SDK surfaces as
  `MessageLockLostError`.
- **Messages**: bodies, properties (`message_id`, `subject`, `correlation_id`,
  `content_type`, `session_id`/group id, etc.), application properties, and
  SDK message batches (batch transfers are unbundled into individual
  deliveries). Broker metadata (`x-opt-sequence-number`,
  `x-opt-enqueued-time`, `x-opt-locked-until`) is added to delivered messages.
- **Message TTL**: the AMQP message header TTL (and absolute expiry when no TTL
  header is present) is honored. Expired messages are removed instead of
  delivered, including messages already in flight.
- **Dead letter**: rejected/dead-lettered messages go to the entity's
  `/$DeadLetterQueue` sub-queue with `DeadLetterReason` and
  `DeadLetterErrorDescription`; receive them with
  `ServiceBusSubQueue.DEAD_LETTER`.
- **Topics and subscriptions**: auto-created when a subscription receiver
  attaches (`topic/Subscriptions/sub`). Sending to the topic fans a copy out
  to every subscription. Messages sent to a topic before its first
  subscription exists are parked and migrated to the first subscription.
- **Scheduling**: `schedule_messages` and `cancel_scheduled_messages` using
  the message's `x-opt-scheduled-enqueue-time` annotation.
- **Sessions**: receivers with a `session_id` (or next-available session
  filter, which picks the first unlocked session with pending messages) only
  receive messages whose session/group id matches. A session is exclusively
  locked by one receiver at a time; competing receivers get
  `com.microsoft:session-cannot-be-locked` (`SessionCannotBeLockedError`).
  Session locks can be renewed with `session.renew_lock`, expire back to the
  queue for redelivery, and are released when the receiver closes or its
  connection drops. Expired sessions surface `com.microsoft:session-lock-lost`
  (`SessionLockLostError`).
- **Auto-provisioning**: queues, topics and subscriptions are created on first
  use; there is no separate admin/config service.

## Limits

- Everything is in-memory and single-process; restarting clears all entities
  and messages.
- Plain TCP AMQP only (no TLS, WebSockets, or AMQP-over-HTTP).
- Lock, session-lock and TTL expiry are driven by the event loop's wall-clock
  checks (next pump, or when the next frame arrives while a connection is
  idle). Default lock/session-lock durations are 30 seconds; override with
  `SERVICEBUS_LOCK_MS` and `SERVICEBUS_SESSION_LOCK_MS` (session defaults to
  the lock value when unset).
- Queue/subscription defaults are not configurable: there is no queue-level
  TTL, dead-letter-on-expiry setting, max delivery count, or admin service.
  Expired messages are dropped rather than dead-lettered, and there is no
  duplicate detection, filtering/SQL rules, or partitioning.
- Sessions are tracked in memory per entity and session id (no persisted
  session state, state get/set, or session browser); `NEXT_AVAILABLE_SESSION`
  selects a queued unlocked session at attach or on first delivery.
- Peeked/deferred/management metadata is intentionally minimal; defer/abandon
  requeue at the back, and management `update-disposition` is supported only
  for tokens currently held by the caller's connection.

## Layout

| File | Purpose |
| --- | --- |
| `codec.blood` | AMQP 1.0 value/frame encoder, decoder, message sections, annotation helpers |
| `broker.blood` | In-memory queues, topic fan-out, scheduled messages and stored message records |
| `delivery.blood` | Delivery state transitions: settlement, TTL expiry, message locks and session leases |
| `server.blood` | Nonblocking poll event loop, AMQP sessions/links, CBS/management handlers, frame encoding |
| `main.blood` | CLI/env port handling and startup |
| `run.sh` | Standalone build-and-launch script |
| `tests/` | `azure-servicebus` pytest integration tests |

## Tests

The integration tests drive the compiled emulator through the real Python SDK
and start it on an ephemeral port automatically.

From the repository root, the test target runs the real `azure-servicebus`
7.15 SDK integration suite from the shared `.venv`:

```bash
make test-servicebus
```

Or run directly:

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m pytest -q servicebus/tests
# Blood unit tests for the broker:
cd servicebus && blood test
```

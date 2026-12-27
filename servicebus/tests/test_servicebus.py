import datetime
import time

import pytest
from azure.servicebus import (
    ServiceBusClient,
    ServiceBusMessage,
    ServiceBusReceiveMode,
    ServiceBusSubQueue,
)
from azure.servicebus.exceptions import (
    MessageLockLostError,
    SessionCannotBeLockedError,
    SessionLockLostError,
)


def _drain(receiver, max_wait_time=1):
    return receiver.receive_messages(max_message_count=100, max_wait_time=max_wait_time)


def test_queue_send_receive_settle_and_properties(client, suffix):
    queue = f"queue-props-{suffix}"
    msg = ServiceBusMessage(
        "hello queue",
        application_properties={"kind": "test", "count": 3},
        subject="subject-1",
        correlation_id="corr-1",
        message_id="msg-1",
    )
    with client.get_queue_sender(queue) as sender:
        sender.send_messages(msg)

    with client.get_queue_receiver(queue, max_wait_time=5) as receiver:
        received = receiver.receive_messages(max_message_count=1, max_wait_time=5)
        assert len(received) == 1
        got = received[0]
        assert str(got) == "hello queue"
        assert got.message_id == "msg-1"
        assert got.subject == "subject-1"
        assert got.correlation_id == "corr-1"
        props = {
            (k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
            for k, v in got.application_properties.items()
        }
        assert props["kind"] == "test"
        assert props["count"] == 3
        assert got.sequence_number is not None
        assert got.locked_until_utc is not None
        assert got.lock_token is not None
        receiver.complete_message(got)

        # completed messages are gone
        assert receiver.receive_messages(max_message_count=1, max_wait_time=1) == []


def test_receive_and_delete_mode(client, suffix):
    queue = f"queue-rad-{suffix}"
    with client.get_queue_sender(queue) as sender:
        sender.send_messages([ServiceBusMessage("one"), ServiceBusMessage("two")])

    with client.get_queue_receiver(
        queue, receive_mode=ServiceBusReceiveMode.RECEIVE_AND_DELETE, max_wait_time=5
    ) as receiver:
        got = receiver.receive_messages(max_message_count=2, max_wait_time=5)
        assert sorted(str(m) for m in got) == ["one", "two"]

    with client.get_queue_receiver(queue, max_wait_time=1) as receiver:
        assert receiver.receive_messages(max_message_count=1, max_wait_time=1) == []


def test_abandon_requeues_message(client, suffix):
    queue = f"queue-abandon-{suffix}"
    with client.get_queue_sender(queue) as sender:
        sender.send_messages(ServiceBusMessage("retry me"))

    with client.get_queue_receiver(queue, max_wait_time=5) as receiver:
        first = receiver.receive_messages(max_message_count=1, max_wait_time=5)
        assert len(first) == 1
        assert str(first[0]) == "retry me"
        receiver.abandon_message(first[0])

        second = receiver.receive_messages(max_message_count=1, max_wait_time=5)
        assert len(second) == 1
        assert str(second[0]) == "retry me"
        receiver.complete_message(second[0])

        assert receiver.receive_messages(max_message_count=1, max_wait_time=1) == []


def test_dead_letter_subqueue(client, suffix):
    queue = f"queue-dlq-{suffix}"
    with client.get_queue_sender(queue) as sender:
        sender.send_messages(ServiceBusMessage("dead payload", time_to_live=datetime.timedelta(seconds=2)))

    with client.get_queue_receiver(queue, max_wait_time=5) as receiver:
        got = receiver.receive_messages(max_message_count=1, max_wait_time=5)
        assert len(got) == 1
        receiver.dead_letter_message(got[0], reason="bad-message", error_description="invalid content")

    # A dead-lettered message survives the original TTL.
    time.sleep(2.1)
    # The original queue is empty after dead-lettering.
    with client.get_queue_receiver(queue, max_wait_time=1) as receiver:
        assert receiver.receive_messages(max_message_count=1, max_wait_time=1) == []

    with client.get_queue_receiver(
        queue, sub_queue=ServiceBusSubQueue.DEAD_LETTER, max_wait_time=5
    ) as dlq:
        got = dlq.receive_messages(max_message_count=1, max_wait_time=5)
        assert len(got) == 1
        assert str(got[0]) == "dead payload"
        assert got[0].dead_letter_reason == "bad-message"
        assert got[0].dead_letter_error_description == "invalid content"
        dlq.complete_message(got[0])


def test_topic_subscription_fanout(client, suffix):
    topic = f"topic-{suffix}"
    sub_a = "subscription-a"
    sub_b = "subscription-b"

    with client.get_subscription_receiver(topic, sub_a, max_wait_time=5) as recv_a, \
            client.get_subscription_receiver(topic, sub_b, max_wait_time=5) as recv_b:
        with client.get_topic_sender(topic) as sender:
            sender.send_messages(
                [ServiceBusMessage("event-1"), ServiceBusMessage("event-2")]
            )

        got_a = recv_a.receive_messages(max_message_count=2, max_wait_time=5)
        got_b = recv_b.receive_messages(max_message_count=2, max_wait_time=5)
        assert sorted(str(m) for m in got_a) == ["event-1", "event-2"]
        assert sorted(str(m) for m in got_b) == ["event-1", "event-2"]
        for m in got_a:
            recv_a.complete_message(m)
        for m in got_b:
            recv_b.complete_message(m)

    # Completing on one subscription does not affect the other subscription.
    with client.get_subscription_receiver(topic, sub_a, max_wait_time=1) as recv_a, \
            client.get_subscription_receiver(topic, sub_b, max_wait_time=1) as recv_b:
        assert recv_a.receive_messages(max_message_count=1, max_wait_time=1) == []
        assert recv_b.receive_messages(max_message_count=1, max_wait_time=1) == []


def test_batch_messages_are_unbundled(client, suffix):
    queue = f"queue-batch-{suffix}"
    with client.get_queue_sender(queue) as sender:
        batch = sender.create_message_batch()
        batch.add_message(ServiceBusMessage("batch-1"))
        batch.add_message(ServiceBusMessage("batch-2"))
        sender.send_messages(batch)

    with client.get_queue_receiver(queue, max_wait_time=5) as receiver:
        got = receiver.receive_messages(max_message_count=2, max_wait_time=5)
        assert sorted(str(m) for m in got) == ["batch-1", "batch-2"]
        for m in got:
            receiver.complete_message(m)


def test_peek_does_not_remove_and_renew_lock(client, suffix):
    queue = f"queue-peek-{suffix}"
    with client.get_queue_sender(queue) as sender:
        sender.send_messages([ServiceBusMessage("peek-1"), ServiceBusMessage("peek-2")])

    with client.get_queue_receiver(queue, max_wait_time=5) as receiver:
        peeked = receiver.peek_messages(max_message_count=2)
        assert [str(m) for m in peeked] == ["peek-1", "peek-2"]
        assert all(m.sequence_number is not None for m in peeked)

        got = receiver.receive_messages(max_message_count=1, max_wait_time=5)
        assert len(got) == 1 and str(got[0]) == "peek-1"
        expiry = receiver.renew_message_lock(got[0])
        assert isinstance(expiry, datetime.datetime)
        assert expiry > datetime.datetime.now(datetime.timezone.utc)
        receiver.complete_message(got[0])

        got2 = receiver.receive_messages(max_message_count=1, max_wait_time=5)
        assert len(got2) == 1 and str(got2[0]) == "peek-2"
        receiver.complete_message(got2[0])


def test_scheduled_messages_and_cancel(client, suffix):
    queue = f"queue-sched-{suffix}"
    with client.get_queue_sender(queue) as sender:
        due = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=1.0)
        seqs = sender.schedule_messages([ServiceBusMessage("scheduled")], due)
        assert len(seqs) == 1 and isinstance(seqs[0], int)

        with client.get_queue_receiver(queue, max_wait_time=1) as receiver:
            assert receiver.receive_messages(max_message_count=1, max_wait_time=0.4) == []
            time.sleep(1.1)
            got = receiver.receive_messages(max_message_count=1, max_wait_time=5)
            assert len(got) == 1 and str(got[0]) == "scheduled"
            receiver.complete_message(got[0])

    queue2 = f"queue-cancel-{suffix}"
    with client.get_queue_sender(queue2) as sender:
        due = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=30)
        seqs = sender.schedule_messages([ServiceBusMessage("cancelled")], due)
        sender.cancel_scheduled_messages(seqs)
    with client.get_queue_receiver(queue2, max_wait_time=1) as receiver:
        assert receiver.receive_messages(max_message_count=1, max_wait_time=0.5) == []


def test_sessions_filter_messages(client, suffix):
    queue = f"queue-sessions-{suffix}"
    with client.get_queue_sender(queue) as sender:
        sender.send_messages(
            [
                ServiceBusMessage("s1-a", session_id="s1"),
                ServiceBusMessage("s2-a", session_id="s2"),
                ServiceBusMessage("s1-b", session_id="s1"),
            ]
        )

    with client.get_queue_receiver(queue, session_id="s2", max_wait_time=5) as receiver:
        got = receiver.receive_messages(max_message_count=2, max_wait_time=5)
        assert [str(m) for m in got] == ["s2-a"]
        assert got[0].session_id == "s2"
        receiver.complete_message(got[0])

    with client.get_queue_receiver(queue, session_id="s1", max_wait_time=5) as receiver:
        got = receiver.receive_messages(max_message_count=2, max_wait_time=5)
        assert sorted(str(m) for m in got) == ["s1-a", "s1-b"]
        assert all(m.session_id == "s1" for m in got)
        for m in got:
            receiver.complete_message(m)


def test_message_ttl_expires_and_preserves_properties(client, suffix):
    queue = f"queue-ttl-{suffix}"
    with client.get_queue_sender(queue) as sender:
        sender.send_messages(
            [
                ServiceBusMessage("expiring", time_to_live=datetime.timedelta(seconds=1)),
                ServiceBusMessage("staying", time_to_live=datetime.timedelta(seconds=30)),
            ]
        )

    time.sleep(1.4)
    with client.get_queue_receiver(queue, max_wait_time=5) as receiver:
        got = receiver.receive_messages(max_message_count=5, max_wait_time=2)
        assert [str(m) for m in got] == ["staying"]
        assert got[0].time_to_live == datetime.timedelta(seconds=30)
        assert got[0].expires_at_utc is not None
        receiver.complete_message(got[0])

    with client.get_queue_receiver(queue, max_wait_time=1) as receiver:
        assert receiver.receive_messages(max_message_count=1, max_wait_time=1) == []


def test_peek_lock_expiry_redelivers_and_old_lock_is_lost(short_lock_client, suffix):
    queue = f"queue-lock-expiry-{suffix}"
    with short_lock_client.get_queue_sender(queue) as sender:
        sender.send_messages(ServiceBusMessage("expire-lock"))

    with short_lock_client.get_queue_receiver(queue, max_wait_time=5) as first:
        msg = first.receive_messages(max_message_count=1, max_wait_time=5)[0]
        assert str(msg) == "expire-lock"
        assert msg.delivery_count == 0
        original_expiry = msg.locked_until_utc
        assert original_expiry is not None

        time.sleep(1.5)

        with short_lock_client.get_queue_receiver(queue, max_wait_time=5) as second:
            redelivered = second.receive_messages(max_message_count=1, max_wait_time=5)[0]
            assert str(redelivered) == "expire-lock"
            assert redelivered.delivery_count == 1
            assert redelivered.locked_until_utc > original_expiry

            # The server rejects renewing a lease that has already expired.
            with pytest.raises(MessageLockLostError):
                first.renew_message_lock(msg)
            with pytest.raises(MessageLockLostError):
                first.complete_message(msg)

            second.complete_message(redelivered)

            assert second.receive_messages(max_message_count=1, max_wait_time=1) == []


def test_message_lock_renewal_extends_lease(short_lock_client, suffix):
    queue = f"queue-lock-renew-{suffix}"
    with short_lock_client.get_queue_sender(queue) as sender:
        sender.send_messages(ServiceBusMessage("renew-me"))

    with short_lock_client.get_queue_receiver(queue, max_wait_time=5) as receiver, \
            short_lock_client.get_queue_receiver(queue, max_wait_time=5) as contender:
        msg = receiver.receive_messages(max_message_count=1, max_wait_time=5)[0]
        assert str(msg) == "renew-me"

        time.sleep(0.7)
        expiry = receiver.renew_message_lock(msg)
        assert isinstance(expiry, datetime.datetime)
        assert expiry > datetime.datetime.now(datetime.timezone.utc)

        # Longer than the original lease, shorter than the renewed lease.
        time.sleep(0.7)
        assert contender.receive_messages(max_message_count=1, max_wait_time=0.2) == []
        receiver.complete_message(msg)


def test_session_exclusivity_renewal_and_release(client, connection_string, suffix):
    queue = f"queue-session-exclusive-{suffix}"
    with client.get_queue_sender(queue) as sender:
        sender.send_messages(
            [
                ServiceBusMessage("s1-a", session_id="s1"),
                ServiceBusMessage("s1-b", session_id="s1"),
            ]
        )

    with client.get_queue_receiver(queue, session_id="s1", max_wait_time=5) as first:
        msg = first.receive_messages(max_message_count=1, max_wait_time=5)[0]
        assert str(msg) == "s1-a"
        assert first.session.session_id == "s1"
        expiry = first.session.renew_lock()
        assert isinstance(expiry, datetime.datetime)
        assert expiry > datetime.datetime.now(datetime.timezone.utc)

        with ServiceBusClient.from_connection_string(connection_string, retry_total=0) as other:
            with pytest.raises(SessionCannotBeLockedError):
                with other.get_queue_receiver(queue, session_id="s1", max_wait_time=5):
                    pass

        first.complete_message(msg)

    # Closing the receiver releases the session lock for the next owner.
    with client.get_queue_receiver(queue, session_id="s1", max_wait_time=5) as second:
        msg2 = second.receive_messages(max_message_count=1, max_wait_time=5)[0]
        assert str(msg2) == "s1-b"
        second.complete_message(msg2)


def test_session_lock_renewal_extends_lease(short_lock_client, suffix):
    queue = f"queue-session-renew-{suffix}"
    with short_lock_client.get_queue_sender(queue) as sender:
        sender.send_messages(ServiceBusMessage("session-renew", session_id="s"))

    with short_lock_client.get_queue_receiver(queue, session_id="s", max_wait_time=5) as receiver:
        msg = receiver.receive_messages(max_message_count=1, max_wait_time=5)[0]
        time.sleep(0.7)
        expiry = receiver.session.renew_lock()
        assert expiry > datetime.datetime.now(datetime.timezone.utc)
        time.sleep(0.7)
        receiver.complete_message(msg)


def test_session_lock_expiry_redelivers_to_new_owner(short_lock_client, suffix):
    queue = f"queue-session-expiry-{suffix}"
    with short_lock_client.get_queue_sender(queue) as sender:
        sender.send_messages(ServiceBusMessage("session-expire", session_id="old"))

    first = short_lock_client.get_queue_receiver(queue, session_id="old", max_wait_time=5)
    first.__enter__()
    try:
        msg = first.receive_messages(max_message_count=1, max_wait_time=5)[0]
        assert str(msg) == "session-expire"
        time.sleep(1.5)
        with pytest.raises(SessionLockLostError):
            first.complete_message(msg)
    finally:
        first.close()

    with short_lock_client.get_queue_receiver(queue, session_id="old", max_wait_time=5) as second:
        redelivered = second.receive_messages(max_message_count=1, max_wait_time=5)[0]
        assert str(redelivered) == "session-expire"
        assert redelivered.delivery_count == 1
        second.complete_message(redelivered)

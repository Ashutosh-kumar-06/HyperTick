"""Redis-backed CRDT tests. Set REDIS_TEST_URL to enable integration cases."""

import os
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

import redis

from swarm_orchestrator.broker.crdt_state import SwarmStateCRDT


REDIS_URL = os.environ.get("REDIS_TEST_URL")


@unittest.skipUnless(REDIS_URL, "set REDIS_TEST_URL to run Redis integration tests")
class RedisCRDTIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.client = redis.from_url(REDIS_URL, decode_responses=True)
        self.task_id = f"crdt-test-{uuid.uuid4()}"
        self.stream = f"swarm:crdt:test:{uuid.uuid4()}"
        self.keys = [f"swarm:crdt:{self.task_id}", self.stream]

    def tearDown(self):
        self.client.delete(*self.keys)
        self.client.close()

    def test_publish_before_subscribe_is_merged_from_stream(self):
        publisher = SwarmStateCRDT(REDIS_URL, "node-publisher")
        subscriber = SwarmStateCRDT(REDIS_URL, "node-subscriber")
        publisher.update_register(self.task_id, "hypothesis", {"name": "prior"})
        publisher.publish_for_sync(self.task_id, self.stream)

        self.assertTrue(subscriber.subscribe_sync(self.task_id, self.stream, timeout=0.5))
        self.assertEqual(subscriber.load(self.task_id)["hypothesis"]["value"], {"name": "prior"})

    def test_subscriber_timeout_is_bounded(self):
        subscriber = SwarmStateCRDT(REDIS_URL, "node-subscriber")
        started = time.monotonic()
        self.assertFalse(subscriber.subscribe_sync(self.task_id, self.stream, timeout=0.15))
        self.assertLess(time.monotonic() - started, 1.0)

    def test_replicas_converge_after_stream_updates(self):
        first = SwarmStateCRDT(REDIS_URL, "node-a")
        second = SwarmStateCRDT(REDIS_URL, "node-b")
        first.update_register(self.task_id, "strategy_source", "source-a")
        first.append_iteration(self.task_id, {"id": "iteration-a"})
        second.update_register(self.task_id, "reflection_notes", "notes-b")
        second.append_iteration(self.task_id, {"id": "iteration-b"})
        first.publish_for_sync(self.task_id, self.stream)
        second.publish_for_sync(self.task_id, self.stream)

        self.assertTrue(first.subscribe_sync(self.task_id, self.stream, timeout=0.5))
        self.assertTrue(second.subscribe_sync(self.task_id, self.stream, timeout=0.5))
        state_a = first.load(self.task_id)
        state_b = second.load(self.task_id)
        self.assertEqual(state_a["strategy_source"], state_b["strategy_source"])
        self.assertEqual(state_a["reflection_notes"], state_b["reflection_notes"])
        self.assertEqual(state_a["iteration_log"], state_b["iteration_log"])
        self.assertEqual(state_a["iteration_counter"], state_b["iteration_counter"])

    def test_messages_published_during_subscriber_disconnect_are_retained(self):
        publisher = SwarmStateCRDT(REDIS_URL, "node-publisher")
        subscriber = SwarmStateCRDT(REDIS_URL, "node-subscriber")
        publisher.update_register(self.task_id, "hypothesis", {"name": "while-disconnected"})
        publisher.publish_for_sync(self.task_id, self.stream)
        subscriber._client.connection_pool.disconnect()

        self.assertTrue(subscriber.subscribe_sync(self.task_id, self.stream, timeout=0.5))
        self.assertEqual(
            subscriber.load(self.task_id)["hypothesis"]["value"],
            {"name": "while-disconnected"},
        )

    def test_concurrent_updates_preserve_orset_entries_and_counter(self):
        first = SwarmStateCRDT(REDIS_URL, "node-a")
        second = SwarmStateCRDT(REDIS_URL, "node-b")

        def append(client, prefix):
            for index in range(20):
                client.append_iteration(self.task_id, {"id": f"{prefix}-{index}"})

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(append, first, "a"), executor.submit(append, second, "b")]
            for future in futures:
                future.result()

        state = first.load(self.task_id)
        self.assertEqual(len(state["iteration_log"]["elements"]), 40)
        self.assertEqual(first.get_iteration_count(self.task_id), 40)

    def test_unavailable_redis_fails_promptly(self):
        unavailable = SwarmStateCRDT("redis://127.0.0.1:1/0", "node-test")
        started = time.monotonic()
        with self.assertRaises(redis.exceptions.RedisError):
            unavailable.load(self.task_id)
        self.assertLess(time.monotonic() - started, 3.0)


if __name__ == "__main__":
    unittest.main()

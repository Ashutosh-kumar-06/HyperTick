import json
import unittest
from types import SimpleNamespace

from swarm_orchestrator.broker.rabbitmq import (
    RESULT_QUEUE_PREFIX,
    declare_result_queue,
    new_result_queue,
)
from swarm_orchestrator.nodes.evaluator import _wait_for_result


def result(task_id: str) -> bytes:
    return json.dumps({"task_id": task_id, "status": "success"}).encode()


class FakeChannel:
    def __init__(self, queues):
        self.queues = queues
        self.acked = []
        self.rejected = []

    def basic_get(self, queue, auto_ack):
        assert auto_ack is False
        messages = self.queues[queue]
        if not messages:
            return None, None, None
        tag, body = messages.pop(0)
        return SimpleNamespace(delivery_tag=tag), None, body

    def basic_ack(self, delivery_tag):
        self.acked.append(delivery_tag)

    def basic_nack(self, delivery_tag, requeue):
        self.rejected.append((delivery_tag, requeue))


class RabbitResultRoutingTests(unittest.TestCase):
    def test_result_queues_are_unique_and_validated(self):
        first = new_result_queue()
        second = new_result_queue()
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith(RESULT_QUEUE_PREFIX))

        declared = []

        class DeclareChannel:
            def queue_declare(self, **kwargs):
                declared.append(kwargs)

        declare_result_queue(DeclareChannel(), first)
        self.assertEqual(declared[0]["queue"], first)
        self.assertEqual(declared[0]["arguments"]["x-expires"], 86_400_000)
        with self.assertRaises(ValueError):
            declare_result_queue(DeclareChannel(), "backtest_result_invalid")

    def test_out_of_order_results_stay_in_their_request_queues(self):
        first_queue, second_queue = new_result_queue(), new_result_queue()
        channel = FakeChannel({
            first_queue: [(1, result("task-a"))],
            second_queue: [(2, result("task-b"))],
        })

        # The second request completes first; neither waiter reads the other's queue.
        second = _wait_for_result(channel, second_queue, "task-b", 0.01)
        first = _wait_for_result(channel, first_queue, "task-a", 0.01)
        self.assertEqual(second.task_id, "task-b")
        self.assertEqual(first.task_id, "task-a")
        self.assertEqual(channel.acked, [2, 1])

    def test_wrong_task_id_is_discarded_and_duplicate_delivery_is_safe(self):
        queue = new_result_queue()
        channel = FakeChannel({queue: [
            (1, result("unknown-task")),
            (2, result("expected-task")),
            (3, result("expected-task")),
        ]})
        received = _wait_for_result(channel, queue, "expected-task", 0.01)
        self.assertEqual(received.task_id, "expected-task")
        self.assertEqual(channel.acked, [1, 2])
        self.assertEqual(len(channel.queues[queue]), 1)

    def test_missing_result_times_out_without_acknowledgement(self):
        queue = new_result_queue()
        channel = FakeChannel({queue: []})
        self.assertIsNone(_wait_for_result(channel, queue, "task-a", 0))
        self.assertEqual(channel.acked, [])


if __name__ == "__main__":
    unittest.main()

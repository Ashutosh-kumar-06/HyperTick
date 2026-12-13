"""Live broker tests. Set RABBITMQ_URL to enable them."""

import json
import os
import unittest
import uuid

import pika

from swarm_orchestrator.broker.rabbitmq import (
    BacktestTaskPayload,
    declare_result_queue,
    declare_topology,
    new_result_queue,
    publish_task,
)
from swarm_orchestrator.nodes.evaluator import _wait_for_result


BROKER_URL = os.environ.get("RABBITMQ_URL")


@unittest.skipUnless(BROKER_URL, "set RABBITMQ_URL to run live RabbitMQ tests")
class RabbitMQRoutingIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.connection = pika.BlockingConnection(pika.URLParameters(BROKER_URL))
        self.channel = self.connection.channel()
        self.channel.confirm_delivery()
        declare_topology(self.channel)
        self.reply_queues = []

    def tearDown(self):
        if self.connection.is_open:
            for queue in self.reply_queues:
                self.channel.queue_delete(queue=queue)
            self.connection.close()

    def _queue(self):
        queue = new_result_queue()
        declare_result_queue(self.channel, queue)
        self.reply_queues.append(queue)
        return queue

    def _task(self, task_id: str, reply_to: str):
        publish_task(self.channel, BacktestTaskPayload(
            task_id=task_id,
            strategy_source="",
            dataset_id="sample_spy_ticks",
            reply_to=reply_to,
        ))

    def _publish_result(self, queue: str, task_id: str, result_id: str | None = None):
        self.channel.basic_publish(
            exchange="",
            routing_key=queue,
            body=json.dumps({"task_id": result_id or task_id, "status": "success"}),
            properties=pika.BasicProperties(delivery_mode=2),
            mandatory=True,
        )

    def test_out_of_order_results_route_to_concurrent_requests(self):
        queue_a, queue_b = self._queue(), self._queue()
        self._task("task-a", queue_a)
        self._task("task-b", queue_b)

        tasks = [self.channel.basic_get("backtest_tasks", auto_ack=False) for _ in range(2)]
        for method, _, body in tasks:
            self.assertIsNotNone(method)
            self.channel.basic_ack(method.delivery_tag)
        task_bodies = [body for _, _, body in tasks]
        self.assertTrue(any(queue_a.encode() in body for body in task_bodies))
        self.assertTrue(any(queue_b.encode() in body for body in task_bodies))

        self._publish_result(queue_b, "task-b")
        self._publish_result(queue_a, "task-a")
        result_b = _wait_for_result(self.channel, queue_b, "task-b", 2)
        result_a = _wait_for_result(self.channel, queue_a, "task-a", 2)
        self.assertEqual(result_b.task_id, "task-b")
        self.assertEqual(result_a.task_id, "task-a")

    def test_duplicate_and_unknown_results_do_not_change_task_result(self):
        queue = self._queue()
        self._publish_result(queue, "task-expected", "unknown-task")
        self._publish_result(queue, "task-expected")
        self._publish_result(queue, "task-expected")

        received = _wait_for_result(self.channel, queue, "task-expected", 2)
        self.assertEqual(received.task_id, "task-expected")
        duplicate = self.channel.basic_get(queue, auto_ack=False)
        self.assertIsNotNone(duplicate[0])
        self.assertEqual(json.loads(duplicate[2])["task_id"], "task-expected")
        self.channel.basic_ack(duplicate[0].delivery_tag)

    def test_unacknowledged_task_is_redelivered_after_worker_channel_closes(self):
        task_id = str(uuid.uuid4())
        queue = self._queue()
        self._task(task_id, queue)
        method, _, body = self.channel.basic_get("backtest_tasks", auto_ack=False)
        self.assertIsNotNone(method)
        self.assertEqual(json.loads(body)["task_id"], task_id)

        # Closing an unacked channel models a worker crash.
        self.channel.close()
        self.channel = self.connection.channel()
        method, _, body = self.channel.basic_get("backtest_tasks", auto_ack=False)
        self.assertIsNotNone(method)
        self.assertTrue(method.redelivered)
        self.assertEqual(json.loads(body)["task_id"], task_id)
        self.channel.basic_ack(method.delivery_tag)


if __name__ == "__main__":
    unittest.main()

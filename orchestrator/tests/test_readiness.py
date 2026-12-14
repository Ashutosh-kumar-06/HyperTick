import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import Response

from swarm_orchestrator import api


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.mongo = MagicMock()
        self.redis_client = MagicMock()
        self.channel = MagicMock()
        self.connection = MagicMock()
        self.connection.channel.return_value = self.channel
        self.channel.queue_declare.return_value = SimpleNamespace(method=SimpleNamespace(consumer_count=1))
        self.mongo_patch = patch.object(api, "mongo_client", self.mongo)
        self.redis_patch = patch("swarm_orchestrator.api.redis.from_url", return_value=self.redis_client)
        self.rabbit_patch = patch("swarm_orchestrator.api.pika.BlockingConnection", return_value=self.connection)
        self.mongo_patch.start()
        self.redis_patch.start()
        self.rabbit_patch.start()

    def tearDown(self):
        self.mongo_patch.stop()
        self.redis_patch.stop()
        self.rabbit_patch.stop()

    def test_ready_requires_dependencies_and_verified_worker_consumer(self):
        response = Response()
        result = asyncio.run(api.readiness_check(response))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["components"]["worker"], "available")
        self.channel.queue_declare.assert_called_once_with(queue="backtest_tasks", passive=True)
        self.connection.close.assert_called_once_with()

    def test_no_consumer_is_not_ready(self):
        self.channel.queue_declare.return_value = SimpleNamespace(method=SimpleNamespace(consumer_count=0))
        response = Response()
        result = asyncio.run(api.readiness_check(response))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(result["components"]["consumer"], "unavailable")
        self.assertEqual(result["components"]["worker"], "unavailable")

    def test_dependency_failure_is_reported_without_stack_details(self):
        self.redis_client.ping.side_effect = RuntimeError("private connection detail")
        response = Response()
        result = asyncio.run(api.readiness_check(response))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(result["components"]["redis"], "unavailable")
        self.assertNotIn("private connection detail", str(result))


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import MagicMock, patch

from swarm_consumer.config import ConsumerSettings
from swarm_consumer.sandbox import SandboxRunner, verify_worker_runtime


class SandboxValidationTests(unittest.TestCase):
    def test_worker_runtime_requires_engine_and_image(self):
        client = MagicMock()
        verify_worker_runtime(client, "trading-swarm-worker:latest")
        client.ping.assert_called_once_with()
        client.images.get.assert_called_once_with("trading-swarm-worker:latest")

    def test_worker_runtime_fails_with_safe_message_when_image_is_missing(self):
        client = MagicMock()
        client.images.get.side_effect = RuntimeError("private daemon detail")
        with self.assertRaisesRegex(RuntimeError, "configured worker image is unavailable") as raised:
            verify_worker_runtime(client, "trading-swarm-worker:latest")
        self.assertNotIn("private daemon detail", str(raised.exception))

    @patch("swarm_consumer.sandbox.docker.DockerClient")
    def test_invalid_dataset_ids_are_rejected_before_docker_call(self, docker_client):
        runner = SandboxRunner(ConsumerSettings())
        for dataset_id in ("../secret", "folder/data", "", ".arrow", "bad name"):
            result = runner.run_backtest("", dataset_id)
            self.assertEqual(result["status"], "runtime_error")
            self.assertIn("Invalid dataset ID", result["stderr"])
        docker_client.assert_called_once()


if __name__ == "__main__":
    unittest.main()

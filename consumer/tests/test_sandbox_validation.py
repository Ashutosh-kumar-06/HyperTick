import unittest
from unittest.mock import patch

from swarm_consumer.config import ConsumerSettings
from swarm_consumer.sandbox import SandboxRunner


class SandboxValidationTests(unittest.TestCase):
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

import unittest
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request

from swarm_orchestrator.api import authenticated_user


def request_with_authorization(value: str = "") -> Request:
    headers = [(b"authorization", value.encode())] if value else []
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers})


class ApiAuthenticationTests(unittest.TestCase):
    def test_development_mode_uses_local_principal(self):
        with patch("swarm_orchestrator.api.settings.auth_required", False):
            self.assertEqual(authenticated_user(request_with_authorization()), "local")

    def test_production_mode_requires_and_validates_bearer_token(self):
        with patch("swarm_orchestrator.api.settings.auth_required", True), patch(
            "swarm_orchestrator.api.settings.api_tokens_json", '{"alice":"secret-one","bob":"secret-two"}'
        ):
            with self.assertRaises(HTTPException) as missing:
                authenticated_user(request_with_authorization())
            self.assertEqual(missing.exception.status_code, 401)
            self.assertEqual(authenticated_user(request_with_authorization("Bearer secret-two")), "bob")
            with self.assertRaises(HTTPException) as invalid:
                authenticated_user(request_with_authorization("Bearer wrong"))
            self.assertEqual(invalid.exception.status_code, 401)

    def test_missing_production_token_configuration_fails_closed(self):
        with patch("swarm_orchestrator.api.settings.auth_required", True), patch(
            "swarm_orchestrator.api.settings.api_tokens_json", "{}"
        ):
            with self.assertRaises(HTTPException) as error:
                authenticated_user(request_with_authorization())
            self.assertEqual(error.exception.status_code, 503)

    def test_job_failure_does_not_publish_internal_error_details(self):
        from swarm_orchestrator import api

        class Collection:
            updates = []

            def update_one(self, query, update):
                self.updates.append(update["$set"])

        collection = Collection()
        with patch.object(api, "jobs_collection", return_value=collection), patch.object(
            api.graph, "stream", return_value=iter([{
                "workflow_error": "private provider response and credential context",
                "failure_stage": "researcher",
                "user_prompt": "private prompt",
            }])
        ):
            api.execute_graph("job-1", {})

        final = collection.updates[-1]
        self.assertEqual(final["status"], "failed")
        self.assertNotIn("private", str(final))
        self.assertNotIn("workflow_error", final.get("result", {}))

    def test_completed_metrics_remain_completed_if_refinement_stops(self):
        from swarm_orchestrator import api
        from swarm_orchestrator.state import BacktestMetrics, BacktestOutcome

        class Collection:
            updates = []

            def update_one(self, query, update):
                self.updates.append(update["$set"])

        collection = Collection()
        completed = BacktestOutcome(
            task_id="private-task",
            status="success",
            metrics=BacktestMetrics(ticks_processed=12, completed_trades=1),
        )
        with patch.object(api, "jobs_collection", return_value=collection), patch.object(
            api.graph, "stream", return_value=iter([{
                "outcome": completed,
                "approved": False,
                "reflection_notes": "private provider error details",
                "workflow_error": "private provider error details",
                "failure_stage": "researcher",
                "iteration": 1,
                "max_iterations": 3,
                "iteration_log": [],
            }])
        ):
            api.execute_graph("private-task", {"max_iterations": 3})

        final = collection.updates[-1]
        self.assertEqual(final["status"], "completed")
        self.assertIsNone(final["error"])
        self.assertEqual(final["result"]["refinement_status"], "stopped")
        self.assertNotIn("private", final["result"]["refinement_message"])
        self.assertEqual(final["result"]["outcome"]["metrics"]["ticks_processed"], 12)


if __name__ == "__main__":
    unittest.main()

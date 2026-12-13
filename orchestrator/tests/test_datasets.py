import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import BackgroundTasks, HTTPException
from starlette.requests import Request

from swarm_orchestrator import api


class DatasetRegistryTests(unittest.TestCase):
    def test_registry_lists_only_existing_safe_arrow_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "spy.arrow").write_bytes(b"arrow")
            (root / "index.json").write_text(json.dumps({
                "spy": {"dataset_id": "ignored", "symbol": "SPY", "output_path": "spy.arrow", "source": "alpaca"},
                "missing": {"output_path": "missing.arrow"},
                "escape": {"output_path": "../secret.arrow"},
            }), encoding="utf-8")
            datasets = api.registered_datasets(root)
            self.assertEqual([item["dataset_id"] for item in datasets], ["spy"])
            self.assertEqual(datasets[0]["output_path"], "spy.arrow")

    def test_backtest_submission_persists_and_schedules_selected_dataset_id(self):
        class Collection:
            inserted = None

            def insert_one(self, value):
                self.inserted = value

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset_id = "alpaca_spy_iex_2024_01_03_2024_01_03"
            (root / f"{dataset_id}.arrow").write_bytes(b"test")
            (root / "index.json").write_text(json.dumps({
                dataset_id: {"dataset_id": dataset_id, "output_path": f"{dataset_id}.arrow", "source": "alpaca"}
            }), encoding="utf-8")
            collection = Collection()
            background = BackgroundTasks()
            request = Request({"type": "http", "method": "POST", "path": "/api/backtests",
                               "headers": [(b"content-length", b"64")]})
            with patch.object(api, "DATA_DIR", root), patch.object(api, "jobs_collection", return_value=collection), \
                 patch.object(api, "enforce_submission_limits"):
                response = asyncio.run(api.submit_backtest(
                    api.RunRequest(prompt="test strategy", dataset_id=dataset_id), background, request, "local",
                ))
            self.assertEqual(response["status"], "queued")
            self.assertEqual(collection.inserted["request"]["dataset_id"], dataset_id)
            self.assertEqual(background.tasks[0].args[1]["dataset_id"], dataset_id)

    def test_unregistered_dataset_cannot_be_submitted(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "index.json").write_text("{}", encoding="utf-8")
            with patch.object(api, "DATA_DIR", Path(directory)):
                with self.assertRaises(HTTPException) as error:
                    api.require_registered_dataset("unknown")
            self.assertEqual(error.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()

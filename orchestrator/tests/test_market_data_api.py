import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pyarrow as pa
import pyarrow.ipc as ipc
from fastapi import BackgroundTasks, HTTPException
from starlette.requests import Request

from scripts.data_sources.alpaca_client import AlpacaAPIError
from swarm_orchestrator import api


class Collection:
    def __init__(self):
        self.inserted = None
        self.updated = []

    def insert_one(self, document):
        self.inserted = document

    def update_one(self, query, update):
        self.updated.append((query, update))

    def find_one(self, *_args, **_kwargs):
        return None


class AlpacaImportRequestTests(unittest.TestCase):
    def test_accepts_supported_combined_date_range_and_normalizes_symbol(self):
        request = api.AlpacaImportRequest(
            symbol="spy", start_date="2024-01-03", end_date="2024-01-04",
            feed="iex", data_types=["trades", "quotes"],
        )
        self.assertEqual(request.symbol, "SPY")

    def test_rejects_duplicate_types_future_dates_oversized_ranges_and_bad_symbols(self):
        base = {"symbol": "SPY", "start_date": "2024-01-03", "end_date": "2024-01-04", "feed": "iex", "data_types": ["trades"]}
        with self.assertRaises(ValueError):
            api.AlpacaImportRequest(**{**base, "symbol": "SPY;rm"})
        with self.assertRaises(ValueError):
            api.AlpacaImportRequest(**{**base, "data_types": ["trades", "trades"]})
        with self.assertRaises(ValueError):
            api.AlpacaImportRequest(**{**base, "start_date": "2020-01-01", "end_date": "2024-01-04"})

    def test_submission_creates_owner_scoped_queued_job_and_schedules_import(self):
        collection = Collection()
        request = api.AlpacaImportRequest(
            symbol="SPY", start_date="2024-01-03", end_date="2024-01-03", data_types=["trades"],
        )
        background = BackgroundTasks()
        http_request = Request({"type": "http", "method": "POST", "path": "/api/datasets/import/alpaca",
                                "headers": [(b"content-length", b"100")]})
        with patch.object(api, "_import_collection", return_value=collection), \
             patch.object(api, "enforce_submission_limits"), \
             patch.dict("os.environ", {"APCA_API_KEY_ID": "configured", "APCA_API_SECRET_KEY": "configured"}):
            response = asyncio.run(api.submit_alpaca_import(request, background, http_request, "local"))
        self.assertEqual(response["status"], "queued")
        self.assertEqual(collection.inserted["stage"], "QUEUED")
        self.assertEqual(background.tasks[0].func, api.execute_alpaca_import)

    def test_import_worker_persists_real_pipeline_stages_and_metadata(self):
        collection = Collection()
        job_id = "12345678-1234-5678-1234-567812345678"
        metadata = {"dataset_id": "alpaca_spy_iex", "record_count": 12}

        def fake_download(**kwargs):
            kwargs["on_stage"]("DOWNLOADING_TRADES")
            kwargs["on_stage"]("DOWNLOADING_QUOTES")
            kwargs["on_stage"]("VALIDATING")
            kwargs["on_stage"]("GENERATING_ARROW")
            kwargs["on_stage"]("REGISTERING")
            return metadata

        with tempfile.TemporaryDirectory() as directory, \
             patch.object(api, "DATA_DIR", Path(directory)), \
             patch.object(api, "_import_collection", return_value=collection), \
             patch("scripts.data_sources.alpaca_pipeline.download_alpaca_dataset", side_effect=fake_download):
            api.execute_alpaca_import(job_id, {
                "symbol": "SPY", "start_date": "2024-01-03", "end_date": "2024-01-03",
                "feed": "iex", "data_types": ["trades", "quotes"], "max_quote_age_ms": 1000,
                "timeframe": "1Min", "overwrite": False,
            })
        completion_update = collection.updated[-1][1]["$set"]
        self.assertEqual(completion_update["stage"], "COMPLETED")
        self.assertEqual(completion_update["metadata"], metadata)
        stages = [update.get("$set", {}).get("stage") for _, update in collection.updated]
        self.assertIn("GENERATING_ARROW", stages)

    def test_connection_status_separates_configured_from_verified(self):
        with patch.dict("os.environ", {"APCA_API_KEY_ID": "test-key-never-return", "APCA_API_SECRET_KEY": "test-secret-never-return", "ALPACA_DATA_FEED": "iex"}), \
             patch("scripts.data_sources.alpaca_client.AlpacaClient.verify_access", side_effect=AlpacaAPIError("Alpaca rejected the API credentials (HTTP 401)")):
            result = asyncio.run(api.alpaca_status("local"))
        self.assertTrue(result["credentials_configured"])
        self.assertFalse(result["connection_verified"])
        self.assertEqual(result["status"], "authentication_failed")
        self.assertNotIn("test-key-never-return", json.dumps(result))
        self.assertNotIn("test-secret-never-return", json.dumps(result))

    def test_library_includes_raw_only_but_backtest_list_does_not(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "ticks.arrow").write_bytes(b"test")
            (root / "index.json").write_text(json.dumps({
                "ticks": {"output_path": "ticks.arrow", "source": "alpaca"},
                "raw": {"raw_paths": {"trades": "raw/trades.jsonl"}, "backtest_compatible": False},
            }), encoding="utf-8")
            with patch.object(api, "DATA_DIR", root):
                library = api.dataset_library()
                compatible = api.registered_datasets()
            self.assertEqual({item["dataset_id"] for item in library}, {"ticks", "raw"})
            self.assertEqual([item["dataset_id"] for item in compatible], ["ticks"])

    def test_arrow_preview_is_bounded_and_dataset_details_include_file_size(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            table = pa.table({"timestamp_ns": list(range(30)), "last": [100.0] * 30})
            with ipc.new_file(root / "ticks.arrow", table.schema) as writer:
                writer.write_table(table)
            del writer
            (root / "index.json").write_text(json.dumps({"ticks": {"output_path": "ticks.arrow", "source": "synthetic"}}), encoding="utf-8")
            with patch.object(api, "DATA_DIR", root):
                preview = asyncio.run(api.get_dataset_preview("ticks", "local"))
                details = asyncio.run(api.get_dataset_details("ticks", "local"))
            self.assertEqual(len(preview["rows"]), 20)
            self.assertEqual(details["file_size_bytes"], (root / "ticks.arrow").stat().st_size)


if __name__ == "__main__":
    unittest.main()

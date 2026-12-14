import asyncio
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException, UploadFile
from httpx import ASGITransport, AsyncClient

from swarm_orchestrator import api


class DatasetUploadTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name)
        self.data_patch = patch.object(api, "DATA_DIR", self.data_dir)
        self.data_patch.start()

    def tearDown(self):
        self.data_patch.stop()
        self.temp_dir.cleanup()

    def upload(self, content: str, filename: str = "ticks.csv"):
        file = UploadFile(file=io.BytesIO(content.encode()), filename=filename)
        return asyncio.run(api.upload_dataset(file, "SPY", "s", "test-user"))

    def test_valid_csv_is_normalized_registered_and_backtest_ready(self):
        result = self.upload(
            "timestamp_ns,bid,ask,last,volume\n"
            "1704067200,100.0,100.1,100.05,10\n"
            "1704067201,100.1,100.2,100.15,12\n"
        )

        dataset = result["dataset"]
        self.assertTrue(result["validation"]["passed"])
        self.assertEqual(dataset["record_count"], 2)
        self.assertNotIn("owner_id", dataset)
        self.assertTrue((self.data_dir / dataset["output_path"]).is_file())
        registry = json.loads((self.data_dir / "index.json").read_text())
        self.assertEqual(registry[dataset["dataset_id"]]["source"], "user_upload")
        self.assertEqual(registry[dataset["dataset_id"]]["owner_id"], "test-user")

    def test_uploaded_datasets_are_only_visible_to_their_owner(self):
        result = self.upload(
            "timestamp_ns,bid,ask,last,volume\n"
            "1704067200,100,100.1,100.05,10\n"
        )
        dataset_id = result["dataset"]["dataset_id"]

        other_user = asyncio.run(api.get_datasets("another-user"))["datasets"]
        owner_datasets = asyncio.run(api.get_datasets("test-user"))["datasets"]

        self.assertNotIn(dataset_id, [item["dataset_id"] for item in other_user])
        owned = next(item for item in owner_datasets if item["dataset_id"] == dataset_id)
        self.assertNotIn("owner_id", owned)

    def test_missing_required_column_is_rejected(self):
        with self.assertRaises(HTTPException) as raised:
            self.upload("timestamp_ns,bid,ask,last\n1704067200,100,100.1,100.05\n")

        self.assertEqual(raised.exception.status_code, 422)
        self.assertEqual(list(self.data_dir.glob("*.arrow")), [])

    def test_unsupported_upload_type_is_rejected(self):
        with self.assertRaises(HTTPException) as raised:
            self.upload("not a dataset", filename="ticks.exe")

        self.assertEqual(raised.exception.status_code, 415)

    def test_multipart_upload_route_returns_validation_summary(self):
        previous = api.app.dependency_overrides.get(api.authenticated_user)
        api.app.dependency_overrides[api.authenticated_user] = lambda: "test-user"
        try:
            async def post_upload():
                transport = ASGITransport(app=api.app)
                async with AsyncClient(transport=transport, base_url="http://test") as client:
                    return await client.post(
                        "/api/datasets/upload",
                        data={"symbol": "SPY", "timestamp_unit": "s"},
                        files={"file": (
                            "ticks.csv",
                            "timestamp_ns,bid,ask,last,volume\n1704067200,100,100.1,100.05,10\n",
                            "text/csv",
                        )},
                    )

            response = asyncio.run(post_upload())
        finally:
            if previous is None:
                api.app.dependency_overrides.pop(api.authenticated_user, None)
            else:
                api.app.dependency_overrides[api.authenticated_user] = previous

        self.assertEqual(response.status_code, 201, response.text)
        self.assertTrue(response.json()["validation"]["passed"])

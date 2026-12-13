import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import pyarrow as pa
import pyarrow.ipc as ipc

from scripts.generate_sample_data import generate
from scripts.ingest_ticks import ingest


class ExistingIngestionCompatibilityTests(unittest.TestCase):
    def test_csv_ingestion_still_generates_arrow_and_registry_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "ticks.csv"
            source.write_text(
                "timestamp_ns,bid,ask,last,volume\n1700000000000000000,99,101,100,3\n",
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                output = ingest(source, root / "datasets", dataset_id="csv_sample", timestamp_unit="ns")
            self.assertTrue(output.exists())
            with pa.memory_map(str(output), "r") as stream:
                table = ipc.open_file(stream).read_all()
            self.assertEqual(table.num_rows, 1)
            registry = json.loads((root / "datasets/index.json").read_text(encoding="utf-8"))
            self.assertEqual(registry["csv_sample"]["source"], "ingested_file")

    def test_synthetic_generator_registers_synthetic_data(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "sample_spy_ticks.arrow"
            generate(output, n_ticks=16, seed=7)
            registry = json.loads((Path(directory) / "index.json").read_text(encoding="utf-8"))
            self.assertTrue(registry["sample_spy_ticks"]["synthetic"])
            with pa.memory_map(str(output), "r") as stream:
                table = ipc.open_file(stream).read_all()
            self.assertEqual(table.num_rows, 16)
            self.assertEqual(table.schema.names, ["timestamp_ns", "bid", "ask", "last", "volume"])


if __name__ == "__main__":
    unittest.main()

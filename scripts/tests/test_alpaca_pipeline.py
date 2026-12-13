import json
import tempfile
import unittest
from pathlib import Path

import pyarrow as pa
import pyarrow.ipc as ipc
import pyarrow.parquet as pq

from scripts.data_sources.alpaca_pipeline import (
    ARROW_SCHEMA,
    build_enriched_files,
    download_alpaca_dataset,
    download_alpaca_raw_dataset,
)


def trade(ts, price=100.5, size=5, trade_id="id-1"):
    return {"t": ts, "p": price, "s": size, "x": "V", "c": [], "i": trade_id, "z": "C"}


def quote(ts, bid=100.0, ask=101.0):
    return {"t": ts, "bp": bid, "ap": ask, "bs": 3, "as": 4, "bx": "V", "ax": "Q", "c": [], "z": "C"}


class FakeAlpaca:
    feed = "iex"

    def __init__(self, trades=None, quotes=None, bars=None):
        self.trades = trades or []
        self.quotes = quotes or []
        self.bars = bars or []

    def iter_trades(self, *_):
        yield from self.trades

    def iter_quotes(self, *_):
        yield from self.quotes

    def iter_bars(self, *_args, **_kwargs):
        yield from self.bars

    def iter_records(self, kind, *_):
        yield from getattr(self, kind)


class AlpacaPipelineTests(unittest.TestCase):
    def test_raw_only_download_registers_non_backtest_dataset(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = FakeAlpaca(trades=[trade("2024-01-03T14:30:00Z")])
            stages = []
            metadata = download_alpaca_raw_dataset(
                symbol="SPY", start="2024-01-03", end="2024-01-03", feed="iex",
                data_types=["trades"], output_dir=root, client=client, on_stage=stages.append,
            )
            self.assertFalse(metadata["backtest_compatible"])
            self.assertEqual(metadata["record_counts"], {"trades": 1})
            self.assertNotIn("output_path", metadata)
            self.assertEqual(stages, ["DOWNLOADING_TRADES", "REGISTERING"])
            registry = json.loads((root / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(registry[metadata["dataset_id"]]["data_type"], "trades")

    def test_download_raw_join_arrow_parquet_and_registry(self):
        api = FakeAlpaca(
            trades=[
                trade("2024-01-03T14:30:00.000000003Z", 100.5, 5, "t1"),
                trade("2024-01-03T14:30:00.000000007Z", 110.5, 7, "t2"),
            ],
            quotes=[
                quote("2024-01-03T14:30:00.000000000Z", 100, 101),
                quote("2024-01-03T14:30:00.000000005Z", 110, 111),
                quote("2024-01-03T14:30:00.000000009Z", 120, 121),
            ],
            bars=[{"t": "2024-01-03T14:30:00Z", "o": 100}],
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = download_alpaca_dataset(
                symbol="spy", start="2024-01-03", end="2024-01-03", feed="iex",
                output_dir=root, max_quote_age_ms=1, include_bars=True, client=api,
            )
            self.assertEqual(result["dataset_id"], "alpaca_spy_iex_2024_01_03_2024_01_03")
            raw_dir = root / Path(result["raw_paths"]["trades"]).parent
            self.assertEqual((raw_dir / "trades.jsonl").read_text().count("\n"), 2)
            self.assertEqual((raw_dir / "quotes.jsonl").read_text().count("\n"), 3)
            arrow_path = root / result["output_path"]
            with pa.memory_map(str(arrow_path), "r") as source:
                table = ipc.open_file(source).read_all()
            self.assertEqual(table.schema, ARROW_SCHEMA)
            self.assertEqual(table.num_rows, 2)
            self.assertEqual(table["timestamp_ns"].to_pylist()[0], 1_704_292_200_000_000_003)
            self.assertEqual(table["bid"].to_pylist(), [100.0, 110.0])
            self.assertEqual(table["volume"].to_pylist(), [5, 7])
            self.assertEqual(table["quote_age_ns"].to_pylist(), [3, 2])
            self.assertEqual(table["event_sequence"].to_pylist(), [0, 1])
            self.assertEqual(table["trade_id"].to_pylist(), ["t1", "t2"])
            self.assertEqual(pq.read_table(root / result["parquet_path"]).num_rows, 2)
            self.assertEqual(json.loads((root / "index.json").read_text())[result["dataset_id"]]["source"], "alpaca")
            self.assertEqual(result["bars_count"], 1)

            class MustNotDownload(FakeAlpaca):
                def iter_trades(self, *_):
                    raise AssertionError("existing dataset should be skipped")
            skipped = download_alpaca_dataset(
                symbol="SPY", start="2024-01-03", end="2024-01-03", feed="iex",
                output_dir=root, max_quote_age_ms=1, client=MustNotDownload(),
            )
            self.assertEqual(skipped["dataset_id"], result["dataset_id"])

    def _write_raw_fixture(self, root, trades, quotes):
        trade_path, quote_path = root / "trades.jsonl", root / "quotes.jsonl"
        trade_path.write_text("".join(json.dumps(row) + "\n" for row in trades), encoding="utf-8")
        quote_path.write_text("".join(json.dumps(row) + "\n" for row in quotes), encoding="utf-8")
        return trade_path, quote_path

    def test_duplicate_timestamp_uses_sequence_without_changing_source_time(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trades, quotes = self._write_raw_fixture(root, [
                trade("2024-01-03T14:30:00Z", 100, 1, "a"),
                trade("2024-01-03T14:30:00Z", 100.1, 2, "b"),
            ], [quote("2024-01-03T14:30:00Z")])
            arrow_path, parquet_path = root / "out.arrow", root / "out.parquet"
            rows, duplicates, excluded = build_enriched_files(trades, quotes, arrow_path, parquet_path, "SPY", 1_000_000)
            self.assertEqual((rows, duplicates, excluded), (2, 1, 0))
            with pa.memory_map(str(arrow_path), "r") as source:
                table = ipc.open_file(source).read_all()
            self.assertEqual(table["timestamp_ns"].to_pylist(), [table["timestamp_ns"][0].as_py()] * 2)
            self.assertEqual(table["event_sequence"].to_pylist(), [0, 1])

    def test_missing_future_stale_crossed_and_duplicate_data_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trade_path, quote_path = self._write_raw_fixture(
                root, [trade("2024-01-03T14:30:00Z")], [quote("2024-01-03T14:30:00.000000001Z")],
            )
            with self.assertRaisesRegex(ValueError, "No quote at or before"):
                build_enriched_files(trade_path, quote_path, root / "a.arrow", root / "a.parquet", "SPY", 1_000)
            trade_path, quote_path = self._write_raw_fixture(
                root, [trade("2024-01-03T14:30:00.000000010Z")], [quote("2024-01-03T14:30:00Z")],
            )
            with self.assertRaisesRegex(ValueError, "Stale quote"):
                build_enriched_files(trade_path, quote_path, root / "b.arrow", root / "b.parquet", "SPY", 5)
            for bad_quote, message in ((quote("2024-01-03T14:30:00Z", 102, 101), "Crossed quote"),
                                       (quote("2024-01-03T14:30:00Z", -1, 101), "negative bid")):
                trade_path, quote_path = self._write_raw_fixture(root, [trade("2024-01-03T14:30:00Z")], [bad_quote])
                with self.assertRaisesRegex(ValueError, message):
                    build_enriched_files(trade_path, quote_path, root / "c.arrow", root / "c.parquet", "SPY", 1000)
            duplicate = quote("2024-01-03T14:30:00Z")
            trade_path, quote_path = self._write_raw_fixture(root, [trade("2024-01-03T14:30:00Z")], [duplicate, duplicate])
            with self.assertRaisesRegex(ValueError, "Duplicate quote"):
                build_enriched_files(trade_path, quote_path, root / "d.arrow", root / "d.parquet", "SPY", 1000)

    def test_trade_price_size_validation_and_registry_skip_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api = FakeAlpaca([trade("2024-01-03T14:30:00Z", 0)], [quote("2024-01-03T14:30:00Z")])
            with self.assertRaisesRegex(ValueError, "Trade price"):
                download_alpaca_dataset(symbol="SPY", start="2024-01-03", end="2024-01-03",
                                        output_dir=root, max_quote_age_ms=1, client=api)
            api = FakeAlpaca([trade("2024-01-03T14:30:00Z", 100, -1)], [quote("2024-01-03T14:30:00Z")])
            with self.assertRaisesRegex(ValueError, "trade field 's'"):
                download_alpaca_dataset(symbol="SPY", start="2024-01-03", end="2024-01-03",
                                        output_dir=root, max_quote_age_ms=1, client=api, overwrite=True)

    def test_empty_provider_results_fail_and_leave_raw_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api = FakeAlpaca([], [quote("2024-01-03T14:30:00Z")])
            with self.assertRaisesRegex(ValueError, "empty data"):
                download_alpaca_dataset(symbol="SPY", start="2024-01-03", end="2024-01-03",
                                        output_dir=root, max_quote_age_ms=1, client=api)
            raw_dir = root / "raw/alpaca/SPY/2024_01_03_2024_01_03"
            self.assertTrue((raw_dir / "trades.jsonl").exists())
            self.assertTrue((raw_dir / "quotes.jsonl").exists())

    def test_canceled_and_incorrect_trades_are_explicitly_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trades, quotes = self._write_raw_fixture(root, [
                {**trade("2024-01-03T14:30:00Z", 100, 1, "bad"), "u": "incorrect"},
                {**trade("2024-01-03T14:30:01Z", 101, 2, "cancel"), "u": "canceled"},
                {**trade("2024-01-03T14:30:02Z", 102, 3, "correct"), "u": "corrected"},
            ], [quote("2024-01-03T14:30:00Z")])
            rows, _, excluded = build_enriched_files(trades, quotes, root / "u.arrow", root / "u.parquet", "SPY", 5_000_000_000)
            self.assertEqual((rows, excluded), (1, 2))
            with pa.memory_map(str(root / "u.arrow"), "r") as source:
                table = ipc.open_file(source).read_all()
            self.assertEqual(table["trade_id"].to_pylist(), ["correct"])


if __name__ == "__main__":
    unittest.main()

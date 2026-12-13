#!/usr/bin/env python3
"""Ingest real tick data (CSV / Parquet) into Arrow IPC format for the C++ engine."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.ipc as ipc
import pyarrow.parquet as pq

CANONICAL_COLUMNS = ("timestamp_ns", "bid", "ask", "last", "volume")

# Common vendor column aliases → canonical names
COLUMN_ALIASES: dict[str, str] = {
    "timestamp": "timestamp_ns",
    "ts": "timestamp_ns",
    "time": "timestamp_ns",
    "datetime": "timestamp_ns",
    "date": "timestamp_ns",
    "bid_price": "bid",
    "ask_price": "ask",
    "price": "last",
    "close": "last",
    "last_price": "last",
    "size": "volume",
    "qty": "volume",
    "quantity": "volume",
}


def _normalize_columns(table: pa.Table, timestamp_unit: str | None) -> pa.Table:
    if table.num_rows == 0:
        raise ValueError("Dataset is empty")
    rename_map = {}
    for col in table.column_names:
        key = col.strip().lower()
        if key in COLUMN_ALIASES:
            rename_map[col] = COLUMN_ALIASES[key]
        elif key in CANONICAL_COLUMNS:
            rename_map[col] = key
    if rename_map:
        table = table.rename_columns([rename_map.get(c, c) for c in table.column_names])

    for required in CANONICAL_COLUMNS:
        if required not in table.column_names:
            raise ValueError(f"Missing required column '{required}'. Found: {table.column_names}")
        if table.column(required).null_count:
            raise ValueError(f"Column '{required}' contains null values")

    ts = table.column("timestamp_ns")
    if pa.types.is_timestamp(ts.type):
        ts_col = pc.cast(pc.cast(ts, pa.timestamp("ns")), pa.int64())
    elif pa.types.is_string(ts.type) or pa.types.is_large_string(ts.type):
        try:
            parsed = pc.strptime(ts, format="%Y-%m-%d %H:%M:%S", unit="ns")
        except pa.ArrowInvalid:
            parsed = pc.strptime(ts, format="%Y-%m-%dT%H:%M:%S", unit="ns")
        ts_col = pc.cast(parsed, pa.int64())
    else:
        if not pa.types.is_integer(ts.type):
            raise ValueError(f"Timestamp column must be integer, Arrow timestamp or string; received {ts.type}")
        if timestamp_unit not in {"s", "ms", "us", "ns"}:
            raise ValueError("Numeric timestamps require --timestamp-unit s|ms|us|ns")
        ts_col = pc.cast(ts, pa.int64())
        scale = {"s": 1_000_000_000, "ms": 1_000_000, "us": 1_000, "ns": 1}[timestamp_unit]
        scaled_values = [int(value) * scale for value in ts_col.to_pylist()]
        if any(value < -(2**63) or value > (2**63 - 1) for value in scaled_values):
            raise ValueError("Timestamp is outside the supported nanosecond int64 range")
        ts_col = pa.array(scaled_values, type=pa.int64())

    normalized = pa.table({
        "timestamp_ns": ts_col,
        "bid": pc.cast(table.column("bid"), pa.float64()),
        "ask": pc.cast(table.column("ask"), pa.float64()),
        "last": pc.cast(table.column("last"), pa.float64()),
        "volume": pc.cast(table.column("volume"), pa.int64()),
    })
    for name in CANONICAL_COLUMNS:
        if normalized.column(name).null_count:
            raise ValueError(f"Column '{name}' contains null values")
    bid = normalized.column("bid")
    ask = normalized.column("ask")
    last = normalized.column("last")
    volume = normalized.column("volume")
    if pc.any(pc.less(bid, 0)).as_py() or pc.any(pc.less_equal(ask, 0)).as_py():
        raise ValueError("Bid must be non-negative and ask must be positive")
    if pc.any(pc.greater(bid, ask)).as_py():
        raise ValueError("Invalid quote: bid exceeds ask")
    if pc.any(pc.less_equal(last, 0)).as_py():
        raise ValueError("Last price must be positive")
    for name in ("bid", "ask", "last"):
        if pc.any(pc.invert(pc.is_finite(normalized.column(name)))).as_py():
            raise ValueError(f"Column '{name}' contains a non-finite price")
    if pc.any(pc.less(volume, 0)).as_py():
        raise ValueError("Volume cannot be negative")

    timestamps = normalized.column("timestamp_ns").combine_chunks()
    values = timestamps.to_numpy(zero_copy_only=False)
    if len(set(values.tolist())) != len(values):
        raise ValueError("Duplicate timestamps are not supported")
    if any(values[index] > values[index + 1] for index in range(len(values) - 1)):
        raise ValueError("Timestamps must be chronologically ordered")
    return normalized


def load_source(path: Path) -> pa.Table:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return pacsv.read_csv(path)
    if suffix in {".parquet", ".pq"}:
        return pq.read_table(path)
    if suffix == ".arrow":
        with pa.memory_map(str(path), "r") as source:
            reader = ipc.open_file(source)
            return reader.read_all()
    raise ValueError(f"Unsupported format: {suffix}. Use .csv, .parquet, or .arrow")


def content_id(table: pa.Table, source: Path) -> str:
    digest = hashlib.sha256()
    digest.update(source.name.encode())
    digest.update(str(len(table)).encode())
    if len(table) > 0:
        for col in CANONICAL_COLUMNS:
            arr = table.column(col)
            digest.update(arr.to_string().encode())
    return digest.hexdigest()[:16]


def write_arrow(table: pa.Table, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with ipc.new_file(str(output), table.schema) as writer:
        writer.write_table(table)


def register_index(index_path: Path, dataset_id: str, meta: dict) -> None:
    index: dict[str, dict] = {}
    if index_path.exists():
        index = json.loads(index_path.read_text(encoding="utf-8"))
    index[dataset_id] = meta
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(index, indent=2), encoding="utf-8")


def ingest(
    source: Path,
    output_dir: Path,
    dataset_id: str | None = None,
    register: bool = True,
    timestamp_unit: str | None = None,
) -> Path:
    table = load_source(source)
    table = _normalize_columns(table, timestamp_unit)

    ds_id = dataset_id or content_id(table, source)
    output = output_dir / f"{ds_id}.arrow"
    write_arrow(table, output)

    meta = {
        "dataset_id": ds_id,
        "source": "ingested_file",
        "data_provider": "local_file",
        "feed": None,
        "synthetic": False,
        "is_synthetic": False,
        "record_count": len(table),
        "rows": len(table),
        "start_ts": int(table.column("timestamp_ns")[0].as_py()) if len(table) else 0,
        "end_ts": int(table.column("timestamp_ns")[-1].as_py()) if len(table) else 0,
        "arrow_path": str(output),
    }

    if register:
        register_index(output_dir / "index.json", ds_id, meta)

    print(json.dumps(meta, indent=2))
    return output


def _alpaca_main() -> None:
    try:
        from scripts.data_sources.alpaca_client import DEFAULT_FEED, load_root_env
        from scripts.data_sources.alpaca_pipeline import download_alpaca_dataset
    except ModuleNotFoundError:
        # `python scripts/ingest_ticks.py` places the scripts directory, rather
        # than repository root, first on sys.path.
        from data_sources.alpaca_client import DEFAULT_FEED, load_root_env
        from data_sources.alpaca_pipeline import download_alpaca_dataset

    load_root_env()
    parser = argparse.ArgumentParser(description="Download and ingest Alpaca historical stock data")
    parser.add_argument("--symbol", required=True, help="Single stock symbol, for example SPY")
    parser.add_argument("--start", required=True, help="Start date/time (UTC date or RFC3339)")
    parser.add_argument("--end", required=True, help="Inclusive end date/time (UTC date or RFC3339)")
    parser.add_argument("--feed", default=os.getenv("ALPACA_DATA_FEED", DEFAULT_FEED), choices=("iex", "sip", "boats", "otc"))
    parser.add_argument("-o", "--output-dir", type=Path, default=Path("data"))
    parser.add_argument("--max-quote-age-ms", type=float, required=True,
                        help="Maximum as-of quote age; stale or missing quotes fail the dataset")
    parser.add_argument("--include-bars", action="store_true", help="Also preserve optional bars as raw JSONL")
    parser.add_argument("--bar-timeframe", default="1Min", help="Bar timeframe when --include-bars is used")
    parser.add_argument("--overwrite", action="store_true", help="Explicitly replace existing dataset and raw files")
    args = parser.parse_args()
    metadata = download_alpaca_dataset(
        symbol=args.symbol, start=args.start, end=args.end, feed=args.feed,
        output_dir=args.output_dir, max_quote_age_ms=args.max_quote_age_ms,
        include_bars=args.include_bars, bar_timeframe=args.bar_timeframe,
        overwrite=args.overwrite,
    )
    print(json.dumps({"dataset_id": metadata["dataset_id"], "record_count": metadata["record_count"],
                      "output_path": metadata["output_path"], "feed": metadata["feed"]}, indent=2))


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "alpaca":
        sys.argv.pop(1)
        _alpaca_main()
        return

    parser = argparse.ArgumentParser(description="Ingest CSV, Parquet, or Arrow files into Arrow IPC")
    parser.add_argument("source", type=Path, help="CSV, Parquet, or Arrow source file")
    parser.add_argument("-o", "--output-dir", type=Path, default=Path("data"))
    parser.add_argument("--dataset-id", type=str, default=None, help="Override content-hash dataset ID")
    parser.add_argument("--timestamp-unit", choices=("s", "ms", "us", "ns"), default=None,
                        help="Unit for numeric source timestamps; required for integer timestamps")
    parser.add_argument("--no-register", action="store_true")
    args = parser.parse_args()

    ingest(args.source, args.output_dir, args.dataset_id, register=not args.no_register,
           timestamp_unit=args.timestamp_unit)


if __name__ == "__main__":
    main()

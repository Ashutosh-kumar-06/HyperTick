"""Stream Alpaca trades/quotes to raw JSONL and a trade-enriched Arrow dataset."""

from __future__ import annotations

import json
import math
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import pyarrow as pa
import pyarrow.ipc as ipc
import pyarrow.parquet as pq

from .alpaca_client import AlpacaClient, alpaca_timestamp, iso_day

ARROW_SCHEMA = pa.schema([
    ("timestamp_ns", pa.int64()),
    ("bid", pa.float64()),
    ("ask", pa.float64()),
    ("last", pa.float64()),
    ("volume", pa.int64()),
    ("bid_size", pa.int64()),
    ("ask_size", pa.int64()),
    ("quote_timestamp_ns", pa.int64()),
    ("quote_age_ns", pa.int64()),
    ("event_sequence", pa.int64()),
    ("symbol", pa.string()),
    ("trade_id", pa.string()),
])


def safe_symbol(symbol: str) -> str:
    value = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,19}", value):
        raise ValueError("Symbol must be a valid stock ticker identifier")
    return value


def _read_registry(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or any(not isinstance(meta, dict) for meta in value.values()):
        raise ValueError(f"Dataset registry has an invalid format: {path}")
    return value


def _register(path: Path, dataset_id: str, metadata: dict[str, Any], *, overwrite: bool) -> None:
    registry = _read_registry(path)
    if dataset_id in registry and not overwrite:
        raise FileExistsError(f"Dataset {dataset_id!r} is already registered; pass --overwrite to replace it")
    registry[dataset_id] = metadata
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        json.dump(registry, tmp, indent=2)
        tmp.write("\n")
        tmp_path = Path(tmp.name)
    tmp_path.replace(path)


def _write_raw(path: Path, records: Iterator[dict[str, Any]], *, overwrite: bool) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    mode = "w" if overwrite else "x"
    try:
        with path.open(mode, encoding="utf-8", newline="\n") as stream:
            for record in records:
                stream.write(json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n")
                count += 1
    except Exception:
        # Keep completed raw records for diagnosis/retry; no credentials are written here.
        raise
    return count


def _records(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid raw JSON at {path}:{line_number}") from exc
            if not isinstance(record, dict):
                raise ValueError(f"Invalid raw record at {path}:{line_number}")
            yield record


def _finite_number(record: dict[str, Any], key: str, kind: str) -> float:
    value = record.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"Invalid or missing {kind} field {key!r}")
    return float(value)


def _nonnegative_int(record: dict[str, Any], key: str, kind: str) -> int:
    value = record.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"Invalid or missing {kind} field {key!r}; expected a non-negative integer")
    return value


def _validated_quotes(path: Path):
    previous_ns: int | None = None
    previous_raw: str | None = None
    for record in _records(path):
        timestamp = record.get("t")
        if not isinstance(timestamp, str):
            raise ValueError("Quote is missing timestamp field 't'")
        timestamp_ns = alpaca_timestamp(timestamp)
        if previous_ns is not None and timestamp_ns < previous_ns:
            raise ValueError("Quote records are out of chronological order")
        raw_fingerprint = json.dumps(record, sort_keys=True, separators=(",", ":"))
        if timestamp_ns == previous_ns and raw_fingerprint == previous_raw:
            raise ValueError("Duplicate quote record detected")
        previous_ns, previous_raw = timestamp_ns, raw_fingerprint
        bid = _finite_number(record, "bp", "quote")
        ask = _finite_number(record, "ap", "quote")
        bid_size = _nonnegative_int(record, "bs", "quote")
        ask_size = _nonnegative_int(record, "as", "quote")
        if bid < 0 or ask <= 0:
            raise ValueError("Quote has a negative bid or non-positive ask")
        if bid > ask:
            raise ValueError("Crossed quote detected (bid exceeds ask)")
        yield timestamp_ns, bid, ask, bid_size, ask_size


def _trade_rows(
    trade_path: Path,
    quote_path: Path,
    symbol: str,
    max_quote_age_ns: int,
    *,
    batch_size: int = 8192,
    on_stage: Callable[[str], None] | None = None,
):
    quote_iter = iter(_validated_quotes(quote_path))
    current_quote = next(quote_iter, None)
    last_quote = None
    previous_trade_ns: int | None = None
    previous_trade_fingerprint: str | None = None
    sequence = 0
    excluded_trade_updates = 0
    columns: dict[str, list[Any]] = {field.name: [] for field in ARROW_SCHEMA}
    duplicate_timestamp_count = 0
    normalization_reported = False

    for trade in _records(trade_path):
        timestamp = trade.get("t")
        if not isinstance(timestamp, str):
            raise ValueError("Trade is missing timestamp field 't'")
        trade_ns = alpaca_timestamp(timestamp)
        if previous_trade_ns is not None and trade_ns < previous_trade_ns:
            raise ValueError("Trade records are out of chronological order")
        fingerprint = json.dumps(trade, sort_keys=True, separators=(",", ":"))
        if trade_ns == previous_trade_ns:
            duplicate_timestamp_count += 1
            if fingerprint == previous_trade_fingerprint:
                raise ValueError("Duplicate trade record detected")
        previous_trade_ns, previous_trade_fingerprint = trade_ns, fingerprint

        update = trade.get("u")
        if update in {"canceled", "incorrect"}:
            excluded_trade_updates += 1
            continue
        if update not in {None, "corrected"}:
            raise ValueError(f"Unknown Alpaca trade update status {update!r}")

        last = _finite_number(trade, "p", "trade")
        volume = _nonnegative_int(trade, "s", "trade")
        if last <= 0:
            raise ValueError("Trade price must be positive")
        while current_quote is not None and current_quote[0] <= trade_ns:
            last_quote = current_quote
            current_quote = next(quote_iter, None)
        if last_quote is None:
            raise ValueError(f"No quote at or before trade timestamp {timestamp}")
        age_ns = trade_ns - last_quote[0]
        if age_ns < 0:
            raise ValueError("Future quote selected for trade; refusing look-ahead enrichment")
        if age_ns > max_quote_age_ns:
            raise ValueError(f"Stale quote ({age_ns}ns) exceeds configured maximum ({max_quote_age_ns}ns)")

        values = {
            "timestamp_ns": trade_ns,
            "bid": last_quote[1],
            "ask": last_quote[2],
            "last": last,
            "volume": volume,
            "bid_size": last_quote[3],
            "ask_size": last_quote[4],
            "quote_timestamp_ns": last_quote[0],
            "quote_age_ns": age_ns,
            "event_sequence": sequence,
            "symbol": symbol,
            "trade_id": str(trade.get("i", "")),
        }
        if on_stage and not normalization_reported:
            on_stage("NORMALIZING")
            normalization_reported = True
        for name, value in values.items():
            columns[name].append(value)
        sequence += 1
        if len(columns["timestamp_ns"]) >= batch_size:
            yield pa.RecordBatch.from_pydict(columns, schema=ARROW_SCHEMA), duplicate_timestamp_count, excluded_trade_updates
            columns = {field.name: [] for field in ARROW_SCHEMA}
            duplicate_timestamp_count = 0
            excluded_trade_updates = 0

    if columns["timestamp_ns"]:
        yield pa.RecordBatch.from_pydict(columns, schema=ARROW_SCHEMA), duplicate_timestamp_count, excluded_trade_updates


def build_enriched_files(
    trade_path: Path,
    quote_path: Path,
    arrow_output: Path,
    parquet_output: Path,
    symbol: str,
    max_quote_age_ns: int,
    on_stage: Callable[[str], None] | None = None,
) -> tuple[int, int, int]:
    arrow_output.parent.mkdir(parents=True, exist_ok=True)
    parquet_output.parent.mkdir(parents=True, exist_ok=True)
    arrow_tmp = arrow_output.with_suffix(arrow_output.suffix + ".tmp")
    parquet_tmp = parquet_output.with_suffix(parquet_output.suffix + ".tmp")
    rows = 0
    duplicate_timestamp_count = 0
    excluded_trade_updates = 0
    arrow_stage_reported = False
    try:
        with arrow_tmp.open("wb") as arrow_stream:
            with ipc.new_file(arrow_stream, ARROW_SCHEMA) as arrow_writer:
                parquet_writer = pq.ParquetWriter(parquet_tmp, ARROW_SCHEMA)
                try:
                    for batch, duplicate_count, excluded_count in _trade_rows(
                        trade_path, quote_path, symbol, max_quote_age_ns, on_stage=on_stage,
                    ):
                        if on_stage and not arrow_stage_reported:
                            on_stage("GENERATING_ARROW")
                            arrow_stage_reported = True
                        arrow_writer.write_batch(batch)
                        parquet_writer.write_batch(batch)
                        rows += batch.num_rows
                        duplicate_timestamp_count += duplicate_count
                        excluded_trade_updates += excluded_count
                finally:
                    parquet_writer.close()
        if rows == 0:
            raise ValueError("Alpaca returned no trades in the requested interval")
        arrow_tmp.replace(arrow_output)
        parquet_tmp.replace(parquet_output)
    except Exception:
        arrow_tmp.unlink(missing_ok=True)
        parquet_tmp.unlink(missing_ok=True)
        raise
    return rows, duplicate_timestamp_count, excluded_trade_updates


def download_alpaca_dataset(
    *,
    symbol: str,
    start: str,
    end: str,
    feed: str = "iex",
    output_dir: Path = Path("data"),
    max_quote_age_ms: float,
    include_bars: bool = False,
    bar_timeframe: str = "1Min",
    overwrite: bool = False,
    client: AlpacaClient | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    symbol = safe_symbol(symbol)
    if not math.isfinite(max_quote_age_ms) or max_quote_age_ms < 0:
        raise ValueError("Maximum quote age must be a finite non-negative number of milliseconds")
    if max_quote_age_ms > (2**63 - 1) / 1_000_000:
        raise ValueError("Maximum quote age exceeds the supported int64 nanosecond range")
    start_day, end_day = iso_day(start), iso_day(end, end=True)
    if start_day > end_day:
        raise ValueError("Start date must not be later than end date")
    if feed not in {"iex", "sip", "boats", "otc"}:
        raise ValueError("Unsupported Alpaca feed")
    start_label = re.sub(r"[^A-Za-z0-9]+", "_", start).strip("_")
    end_label = re.sub(r"[^A-Za-z0-9]+", "_", end).strip("_")
    symbol_label = re.sub(r"[^A-Za-z0-9_-]+", "_", symbol.lower()).strip("_")
    dataset_id = f"alpaca_{symbol_label}_{feed}_{start_label}_{end_label}"
    registry_path = output_dir / "index.json"
    registry = _read_registry(registry_path)
    output_arrow = output_dir / f"{dataset_id}.arrow"
    if dataset_id in registry and not overwrite:
        if output_arrow.exists():
            return registry[dataset_id]
        raise FileExistsError(f"Dataset {dataset_id!r} is registered but its Arrow file is missing; pass --overwrite to repair it")
    if output_arrow.exists() and not overwrite:
        raise FileExistsError(f"{output_arrow} already exists; pass --overwrite to replace it")

    api = client or AlpacaClient(feed=feed)
    if api.feed != feed:
        raise ValueError("Alpaca client feed and requested output feed do not match")
    range_label = f"{start_label}_{end_label}"
    raw_dir = output_dir / "raw" / "alpaca" / symbol / range_label
    trade_path, quote_path = raw_dir / "trades.jsonl", raw_dir / "quotes.jsonl"
    if on_stage:
        on_stage("DOWNLOADING_TRADES")
    trade_count = _write_raw(trade_path, api.iter_trades(symbol, start, end), overwrite=overwrite)
    if on_stage:
        on_stage("DOWNLOADING_QUOTES")
    quote_count = _write_raw(quote_path, api.iter_quotes(symbol, start, end), overwrite=overwrite)
    if trade_count == 0 or quote_count == 0:
        raise ValueError(f"Alpaca returned empty data (trades={trade_count}, quotes={quote_count}); raw files were preserved")

    bars_count = 0
    bars_path = raw_dir / "bars.jsonl"
    if include_bars:
        if on_stage:
            on_stage("DOWNLOADING_BARS")
        bars_count = _write_raw(
            bars_path,
            api.iter_bars(symbol, start, end, timeframe=bar_timeframe),
            overwrite=overwrite,
        )

    max_quote_age_ns = int(max_quote_age_ms * 1_000_000)
    parquet_path = output_dir / "processed" / "alpaca" / symbol / f"{range_label}.parquet"
    if on_stage:
        on_stage("VALIDATING")
    row_count, duplicate_timestamp_count, excluded_trade_updates = build_enriched_files(
        trade_path, quote_path, output_arrow, parquet_path, symbol, max_quote_age_ns, on_stage=on_stage,
    )
    created = datetime.now(timezone.utc).isoformat()
    metadata = {
        "dataset_id": dataset_id,
        "symbol": symbol,
        "data_provider": "alpaca",
        "source": "alpaca",
        "feed": feed,
        "start_date": start_day,
        "end_date": end_day,
        "record_count": row_count,
        "rows": row_count,
        "trade_count": trade_count,
        "quote_count": quote_count,
        "bars_count": bars_count if include_bars else None,
        "timestamp_unit": "ns",
        "schema_version": 2,
        "created_at": created,
        "output_path": output_arrow.name,
        "arrow_path": str(output_arrow),
        "parquet_path": str(parquet_path),
        "raw_paths": {
            "trades": str(trade_path.relative_to(output_dir)),
            "quotes": str(quote_path.relative_to(output_dir)),
            **({"bars": str(bars_path.relative_to(output_dir))} if include_bars else {}),
        },
        "data_quality_summary": {
            "missing_quotes": 0,
            "stale_quotes": 0,
            "crossed_quotes": 0,
            "duplicate_trade_timestamps": duplicate_timestamp_count,
            "excluded_canceled_or_incorrect_trade_updates": excluded_trade_updates,
            "max_quote_age_ms": max_quote_age_ms,
            "unmatched_or_stale_policy": "reject dataset; preserve downloaded raw JSONL",
        },
        "synthetic": False,
        "is_synthetic": False,
        "market_data_semantics": "Trades enriched with the latest quote at or before each trade; quote sizes are top-of-book snapshots, not full depth.",
    }
    if on_stage:
        on_stage("REGISTERING")
    _register(registry_path, dataset_id, metadata, overwrite=overwrite)
    return metadata


def download_alpaca_raw_dataset(
    *,
    symbol: str,
    start: str,
    end: str,
    feed: str,
    data_types: list[str],
    output_dir: Path = Path("data"),
    bar_timeframe: str = "1Min",
    overwrite: bool = False,
    client: AlpacaClient | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Download selected raw records without fabricating an Arrow backtest dataset."""
    symbol = safe_symbol(symbol)
    start_day, end_day = iso_day(start), iso_day(end, end=True)
    if start_day > end_day:
        raise ValueError("Start date must not be later than end date")
    if feed not in {"iex", "sip", "boats", "otc"}:
        raise ValueError("Unsupported Alpaca feed")
    kinds = sorted(set(data_types))
    if not kinds or any(kind not in {"trades", "quotes", "bars"} for kind in kinds):
        raise ValueError("Choose one or more supported raw data types")
    if "bars" in kinds and not bar_timeframe.strip():
        raise ValueError("A timeframe is required for bar data")

    start_label = re.sub(r"[^A-Za-z0-9]+", "_", start).strip("_")
    end_label = re.sub(r"[^A-Za-z0-9]+", "_", end).strip("_")
    symbol_label = re.sub(r"[^A-Za-z0-9_-]+", "_", symbol.lower()).strip("_")
    kinds_label = "_".join(kinds)
    dataset_id = f"alpaca_{symbol_label}_{feed}_{kinds_label}_{start_label}_{end_label}"
    registry_path = output_dir / "index.json"
    registry = _read_registry(registry_path)
    if dataset_id in registry and not overwrite:
        raise FileExistsError(f"Dataset {dataset_id!r} already exists; choose overwrite to replace it")

    api = client or AlpacaClient(feed=feed)
    if api.feed != feed:
        raise ValueError("Alpaca client feed and requested output feed do not match")
    range_label = f"{start_label}_{end_label}"
    raw_dir = output_dir / "raw" / "alpaca" / symbol / range_label
    counts: dict[str, int] = {}
    paths: dict[str, str] = {}
    for kind in kinds:
        if on_stage:
            on_stage(f"DOWNLOADING_{kind.upper()}")
        raw_path = raw_dir / f"{kind}.jsonl"
        records = (
            api.iter_bars(symbol, start, end, timeframe=bar_timeframe)
            if kind == "bars" else api.iter_records(kind, symbol, start, end)
        )
        counts[kind] = _write_raw(raw_path, records, overwrite=overwrite)
        paths[kind] = str(raw_path.relative_to(output_dir))

    if not any(counts.values()):
        raise ValueError("Alpaca returned no records for the requested data types and date range")
    if on_stage:
        on_stage("REGISTERING")
    created = datetime.now(timezone.utc).isoformat()
    metadata = {
        "dataset_id": dataset_id,
        "symbol": symbol,
        "data_provider": "alpaca",
        "source": "alpaca",
        "feed": feed,
        "start_date": start_day,
        "end_date": end_day,
        "record_count": sum(counts.values()),
        "record_counts": counts,
        "raw_paths": paths,
        "timestamp_unit": "ns",
        "schema_version": 2,
        "created_at": created,
        "data_type": ",".join(kinds),
        "synthetic": False,
        "is_synthetic": False,
        "backtest_compatible": False,
        "status": "raw_import_complete",
        "data_quality_summary": {"raw_records_preserved": True, "normalized_arrow_generated": False},
    }
    _register(registry_path, dataset_id, metadata, overwrite=overwrite)
    return metadata

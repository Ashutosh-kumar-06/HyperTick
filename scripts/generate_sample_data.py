#!/usr/bin/env python3
"""Generate a sample Arrow tick dataset for integration testing."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from datetime import datetime, timezone

import pyarrow as pa
import pyarrow.ipc as ipc
import numpy as np


def generate(output: Path, n_ticks: int = 50_000, seed: int = 42, scenario: str = "random_walk") -> None:
    if n_ticks < 2:
        raise ValueError("A dataset must contain at least two ticks")
    rng = np.random.default_rng(seed)
    timestamps = np.arange(n_ticks, dtype=np.int64) * 1_000_000_000
    if scenario == "steady_uptrend":
        # A deliberately simple, monotonic synthetic path for smoke-testing a
        # long-only strategy. It is not representative of real market behavior.
        index = np.arange(n_ticks, dtype=np.float64)
        lasts = 100.0 + (0.002 * index) + (0.12 * np.sin(index / 100.0))
        bids = lasts - 0.005
        asks = lasts + 0.005
        volumes = rng.integers(1_000, 10_000, size=n_ticks, dtype=np.int64)
    else:
        price = 450.0
        bids, asks, lasts, volumes = [], [], [], []
        for _ in range(n_ticks):
            price += rng.normal(0, 0.05)
            spread = 0.01
            bids.append(price - spread / 2)
            asks.append(price + spread / 2)
            lasts.append(price)
            volumes.append(int(rng.integers(100, 10_000)))

    table = pa.table({
        "timestamp_ns": timestamps,
        "bid": pa.array(bids, type=pa.float64()),
        "ask": pa.array(asks, type=pa.float64()),
        "last": pa.array(lasts, type=pa.float64()),
        "volume": pa.array(volumes, type=pa.int64()),
    })

    output.parent.mkdir(parents=True, exist_ok=True)
    with ipc.new_file(str(output), table.schema) as writer:
        writer.write_table(table)

    registry_path = output.parent / "index.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8")) if registry_path.exists() else {}
    dataset_id = output.stem
    registry[dataset_id] = {
        "dataset_id": dataset_id,
        "symbol": "SPY",
        "source": "synthetic",
        "data_provider": "synthetic",
        "feed": None,
        "synthetic": True,
        "is_synthetic": True,
        "record_count": n_ticks,
        "rows": n_ticks,
        "timestamp_unit": "ns",
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "output_path": output.name,
        "arrow_path": str(output),
        "data_quality_summary": {
            "seed": seed,
            "scenario": scenario,
            "generator": "scripts/generate_sample_data.py",
        },
    }
    registry_path.write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")

    print(f"Wrote {n_ticks} ticks to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("-o", "--output", type=Path, default=Path("data/sample_spy_ticks.arrow"))
    parser.add_argument("-n", "--num-ticks", type=int, default=50_000)
    parser.add_argument("--large", action="store_true", help="Generate 2M ticks for benchmark")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--scenario", choices=("random_walk", "steady_uptrend"), default="random_walk")
    args = parser.parse_args()
    n_ticks = 2_000_000 if args.large else args.num_ticks
    generate(args.output, n_ticks, seed=args.seed, scenario=args.scenario)

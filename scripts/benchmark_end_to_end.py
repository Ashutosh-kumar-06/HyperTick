#!/usr/bin/env python3
"""Measure API-to-job completion latency without printing credentials."""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import time
import urllib.error
import urllib.request


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int((len(ordered) * fraction + 0.999999) - 1)))
    return ordered[index]


def request_json(url: str, token: str | None, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--dataset", default="sample_spy_ticks.arrow")
    parser.add_argument("--prompt", default="Use a 20-period Bollinger mean-reversion strategy on SPY")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--poll-ms", type=int, default=500)
    args = parser.parse_args()
    if args.repetitions < 1 or args.repetitions > 100:
        parser.error("--repetitions must be between 1 and 100")

    api = args.api.rstrip("/")
    token = os.environ.get("HYPERTICK_API_TOKEN")
    latencies_ms: list[float] = []
    terminal_statuses: list[str] = []
    ticks_processed = 0
    start_cpu = time.process_time()
    start_wall = time.perf_counter()

    for _ in range(args.repetitions):
        started = time.perf_counter()
        submitted = request_json(f"{api}/api/backtests", token, {
            "prompt": args.prompt,
            "dataset_id": args.dataset,
            "max_iterations": 1,
        })
        job_id = submitted["job_id"]
        while True:
            job = request_json(f"{api}/api/backtests/{job_id}", token)
            if job["status"] in {"completed", "failed", "timed_out"}:
                break
            time.sleep(args.poll_ms / 1000.0)
        latencies_ms.append((time.perf_counter() - started) * 1000.0)
        terminal_statuses.append(job["status"])
        outcome = (job.get("result") or {}).get("outcome") or {}
        metrics = outcome.get("metrics") or {}
        ticks_processed += int(metrics.get("ticks_processed", 0))

    elapsed = time.perf_counter() - start_wall
    cpu = time.process_time() - start_cpu
    report = {
        "benchmark": "end_to_end_api_to_job_completion",
        "api_origin": api,
        "dataset_id": args.dataset,
        "repetitions": args.repetitions,
        "total_ticks_processed": ticks_processed,
        "run_latency_ms_p50": percentile(latencies_ms, 0.50),
        "run_latency_ms_p95": percentile(latencies_ms, 0.95),
        "run_latency_ms_p99": percentile(latencies_ms, 0.99),
        "mean_run_latency_ms": statistics.fmean(latencies_ms),
        "terminal_statuses": terminal_statuses,
        "client_process_cpu_pct_of_one_core": (cpu / elapsed * 100.0) if elapsed > 0 else 0.0,
        "hardware": {
            "platform": platform.platform(),
            "processor": platform.processor() or "unknown",
            "logical_cores": os.cpu_count() or 0,
        },
        "note": "End-to-end latency includes polling interval and configured LLM time; server CPU/memory must be collected separately.",
    }
    print(json.dumps(report, indent=2))
    if any(state != "completed" for state in terminal_statuses):
        raise SystemExit(2)


if __name__ == "__main__":
    main()

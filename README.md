<div align="center">
  <img src="https://raw.githubusercontent.com/lucide-icons/lucide/main/icons/zap.svg" width="90" height="90" alt="HyperTick Icon"/>
  <h1>HyperTick</h1>
  <p><b>Distributed Quantitative Backtesting and Simulation Engine</b></p>
  
  [![C++](https://img.shields.io/badge/C%2B%2B-20-purple.svg)](https://isocpp.org/)
  [![Python](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](https://python.org)
  [![Apache Arrow](https://img.shields.io/badge/Apache_Arrow-Zero--Copy-red.svg)](https://arrow.apache.org/)
  [![SIMD](https://img.shields.io/badge/SIMD-AVX2%20%2F%20FMA-green.svg)](https://en.wikipedia.org/wiki/Advanced_Vector_Extensions)
  [![RabbitMQ](https://img.shields.io/badge/RabbitMQ-AMQP%20QoS-orange.svg)](https://www.rabbitmq.com/)
  [![Redis](https://img.shields.io/badge/Redis-CRDT%20LWW--Register-darkred.svg)](https://redis.io/)
  [![React](https://img.shields.io/badge/React-19-61DAFB.svg)](https://reactjs.org/)
  [![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
</div>

<hr/>

## 🚀 Overview

**HyperTick** combines a C++20 simulation engine with a LangGraph orchestration service. Engine throughput and latency depend on dataset, strategy, container limits and hardware; the repository does not publish a fixed performance result without a reproducible run report.

The worker provides memory-mapped Arrow IPC input, AVX2/FMA metric reductions where supported, and Docker-based strategy compilation/execution. Sandbox isolation and distributed deployment limitations are documented in this guide and in `docs/ENGINEERING_FIX_LOG.md`.

---

## 🧠 System Architecture

```mermaid
graph TD;
    UI[React Vite Dashboard] <-->|HTTP/REST| API[FastAPI Swarm Orchestrator];
    API --> Agent[LangGraph AI Agents];
    Agent <-->|Lock-Free Sync| Redis[(Redis CRDT State)];
    Agent -- "C++ Strategy" --> RMQ((RabbitMQ AMQP Exchange));
    RMQ -->|QoS prefetch=1| Consumer[Stateless Consumer Worker];
    Consumer -->|Isolate & dlopen| Sandbox[C++ Docker Sandbox];
    Dataset[(Arrow IPC mmap)] -->|Zero-Copy Batches| Sandbox;
    Sandbox -->|AVX2 SIMD Metrics| Result[Backtest Results];
    Result --> RMQ;
    RMQ --> Evaluator[Evaluator Agent];
    Evaluator -->|Approved Strategies| Mongo[(MongoDB Catalog)];
```

### Components
1. **Low-Latency C++20 Core (`worker/`):**
   * **`ColumnarTickStore`:** Memory-maps Arrow record batches using Structure-of-Arrays (SoA) layout.
   * **`BacktestEngine`:** Monolithic hot event loop (`Tick → Market → Strategy → Signal → OMS → Fill`) with batch prefetching.
   * **`OrderMatchingSimulator`:** Matches market and limit orders with FIFO arrival order, partial fills, cancellation/expiry, commissions, slippage, cash and position limits. The documented simplified liquidity model makes at most 10% of reported tick volume available per simulator per tick; the data has no order-book depth, so this does not model market depth or price-time queue priority.
   * **`SimdMetrics`:** Vectorized reduction routines computing sum, variance, Sharpe ratio, and maximum drawdown via 256-bit AVX2 registers.
2. **Distributed Queue & Sandbox Consumer (`consumer/`):**
   * Listens on RabbitMQ with `prefetch=1` backpressure.
   * Ephemerally compiles AI-synthesized or custom strategy code with `-O3` into dynamic shared objects (`.so`).
   * Loads modules via `dlopen()` and executes under strict cgroup memory and CPU constraints.
3. **Orchestrator Swarm (`orchestrator/`):**
   * Multi-agent research loop (Researcher, Coder, Evaluator) managed via LangGraph.
   * Self-correcting feedback mechanism: If Sharpe ratio or drawdown fail KPI constraints, reflection notes feed back into the synthesis engine.
  * Optional Redis-backed CRDT synchronization uses LWW registers, observed-remove sets, grow-only counters, and Redis Streams. Synchronization is disabled by default for single-node operation.
4. **Interactive Dashboard (`frontend/`):**
   * Minimalist dotted-white UI with elevated shadow cards to trigger backtests, inspect live agent iteration logs, and review full-length C++ code.

---

## ⚡ Performance Optimizations

| Technique | Implementation | Systems Impact |
|---|---|---|
| **Zero-Copy Columnar IPC** | `ColumnarTickStore.cpp` | Memory-mapped Arrow files eliminate heap allocations during tick traversal. |
| **CPU Cache Prefetching** | `BacktestEngine.cpp` | Batch-level hardware prefetching (`_mm_prefetch`) keeps L1/L2 caches warm. |
| **AVX2 SIMD Vectorization** | `SimdMetrics.hpp` | Computes returns variance across 4 doubles per cycle using FMA instructions. |
| **Dynamic Shared Library Linking** | `sandbox.py` + `dlopen` | Avoids recompiling the entire engine; dynamically loads strategy plugins in milliseconds. |
| **Distributed Backpressure** | `RabbitMQ (prefetch=1)` | Prevents worker starvation and memory exhaustion under concurrent submission bursts. |

---

## 📂 Repository Structure

```text
HyperTick/
├── data/                      # Sample datasets (sample_spy_ticks.arrow)
├── worker/                    # High-throughput C++20 simulation core
│   ├── include/               # StrategyInterface, BacktestEngine, OMS, SIMD headers
│   ├── src/                   # OrderMatchingSimulator, ColumnarTickStore, main
│   ├── strategies/            # Example quantitative strategies (e.g. Bollinger bands)
│   └── CMakeLists.txt         # Release build flags (-O3, -mavx2, -mfma)
├── consumer/                  # Distributed execution worker (RabbitMQ → Docker sandbox)
│   └── src/swarm_consumer/    # Task consumer and sandbox process isolation
├── orchestrator/              # LangGraph multi-agent orchestration & FastAPI service
│   ├── src/swarm_orchestrator/
│   │   ├── nodes/             # Researcher, Coder, Evaluator nodes
│   │   ├── broker/            # Redis CRDT state synchronization & RabbitMQ client
│   │   └── api.py             # REST API endpoints
├── frontend/                  # React 19 + TypeScript + Vite web dashboard
├── scripts/                   # Data ingestion tools (CSV/Parquet → Arrow IPC)
└── docker-compose.yml         # Multi-service infrastructure orchestration
```

---

## Quick Start

### Requirements

- Docker Desktop running with its **Linux containers** engine (or Docker Engine on Linux).
- Python 3.11 or newer for dataset generation and ingestion.
- Node.js and npm for the web dashboard.
- An API key for one supported LLM provider (`openai`, `gemini`, or `groq`) to run the agent workflow. Alpaca credentials are only needed for Alpaca data ingestion.

### 1. Configure the backend

In PowerShell, from the repository root:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Set the key matching `LLM_PROVIDER` and choose a model supported by that provider. Keep the Compose service URLs using the hostnames `rabbitmq`, `redis`, and `mongodb`; `localhost` does not resolve to these services from inside containers. Replace the example database and broker passwords with strong values, updating each password in both its service variable and URL. Use URL-safe passwords or percent-encode special characters in URLs. Keep API keys out of frontend `VITE_*` variables and out of source control. For Bash, use `test -f .env || cp .env.example .env` instead. Never commit the populated `.env` file.

### 2. Create a local dataset

The sample Arrow file is generated locally and is not included in a fresh checkout. From the repository root, run:

```powershell
python -m pip install -r scripts/requirements-ingest.txt
python scripts/generate_sample_data.py --large -o data/sample_spy_ticks.arrow
```

The script creates the Arrow dataset and registers it in `data/index.json`. Omit `--large` for a smaller 50,000-tick sample. You can also ingest CSV or Parquet with `python scripts/ingest_ticks.py <file> -o data/`, or follow [Using Real Historical Market Data](#using-real-historical-market-data) to download from Alpaca.

### 3. Start the backend services

Make sure Docker Desktop is running, then start the complete local stack:

```powershell
docker info
docker compose --profile full up --build -d
```

The `full` profile starts RabbitMQ, Redis, MongoDB, the API orchestrator, and the queue consumer. Compose builds `trading-swarm-worker:latest` first; the consumer uses it to compile and run generated strategies in isolated containers. The dataset directory is mounted into the API and consumer, so generate or ingest datasets on the host before submitting a run.

Check service status and API readiness:

```powershell
docker compose --profile full ps
Invoke-RestMethod http://localhost:8000/api/health
Invoke-RestMethod http://localhost:8000/api/ready
Invoke-RestMethod http://localhost:8000/api/datasets
```

The API should report `ok` and `ready`, and the dataset endpoint should list the registered dataset.

### 4. Start the dashboard

Open a second terminal:

```powershell
Set-Location frontend
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173), select a dataset, enter a strategy prompt, and submit a backtest. The dashboard polls the asynchronous job and displays its status and result. The API is at [http://localhost:8000](http://localhost:8000).

To stop the stack while preserving its database and queue volumes:

```powershell
docker compose --profile full down
```

### Run a backtest through the API

The dashboard is the easiest way to submit a job. The equivalent asynchronous API flow is:

```powershell
$job = Invoke-RestMethod -Method Post http://localhost:8000/api/backtests `
  -ContentType 'application/json' `
  -Body '{"prompt":"Simple moving average crossover on SPY","dataset_id":"sample_spy_ticks","max_iterations":1}'
$job
Invoke-RestMethod "http://localhost:8000/api/backtests/$($job.job_id)"
```

The POST returns a `job_id`; poll the GET endpoint until its status is `completed`, `failed`, or `timed_out`. If authentication is enabled, send the user bearer token in the `Authorization` header. The legacy synchronous endpoint is `POST /api/run`.

### Data research dashboard

The dashboard's **Real Market Data** tab checks Alpaca from the backend and reports credential configuration separately from connection verification. It does not accept or return Alpaca keys. Submit imports with `POST /api/datasets/import/alpaca`, poll `GET /api/datasets/import/{job_id}`, and inspect the provider status at `GET /api/data-sources/alpaca/status`. Import progress is based on persisted stage events; a stage only appears after the backend actually enters it. Date limits are validated before a request is queued.

Use `GET /api/datasets/library` for the full dataset registry, `GET /api/datasets/{dataset_id}` for metadata, and `GET /api/datasets/{dataset_id}/preview` for a bounded preview. The existing `GET /api/datasets` endpoint continues to list only datasets readable by the C++ backtest worker. Standalone trades, quotes, or bars imports are preserved as raw provider JSONL and are marked as not backtest compatible; combined trades and quotes produce the validated enriched Arrow dataset needed by the worker. The UI exposes this distinction when selecting data.

Backtest execution and strategy evaluation have separate states: a completed run may still be rejected by the evaluator. Results include only metrics emitted by the worker. Available charts use the worker's sampled equity/drawdown/cumulative-return series, realized trade P&L histogram, and UTC daily returns. Tick latency percentiles and total execution time are shown as engine measurements; unavailable trading metrics are omitted.

### Single-host consumer scaling

For local load testing, the cluster overlay can scale consumers on one Docker host:

```powershell
docker compose -f docker-compose.yml -f docker-compose.cluster.yml --profile full up --build -d --scale consumer=5
```

This does not schedule workloads across multiple machines. Compose volumes, the host Docker socket, credentials, and network exposure need dedicated operational planning before public deployment.

### Agent-state synchronization

Single-node development keeps `ENABLE_CRDT_SYNC=false`; the workflow carries its current state directly and uses the Redis iteration cache for prior attempts. Multi-replica orchestrators can enable synchronization with `ENABLE_CRDT_SYNC=true`. Peer updates are appended to a bounded Redis Stream, so a subscriber can merge updates published before it connected. Register and iteration updates use Redis optimistic transactions with bounded retries. Streams and state expire after 24 hours; this provides bounded eventual convergence for retained published updates, not permanent history or strong consistency. Leave `CRDT_NODE_ID` empty to generate a per-process identity, or provide a distinct stable ID for each orchestrator process.

The equity curve starts at configured initial capital and records mark-to-market equity for each observed tick. Sharpe uses one observed tick as one return period and subtracts `RISK_FREE_RATE_PER_PERIOD`. It remains unannualized by default; set `RETURN_PERIODS_PER_YEAR` only when the dataset's return frequency is known. The result is not a minute-level Sharpe unless the data and configuration define minute periods.

## Using Real Historical Market Data

Create an Alpaca account and generate Market Data API credentials in its dashboard. Add them to the backend root `.env`; the checked-in [`.env.example`](.env.example) contains placeholders only:

```dotenv
APCA_API_KEY_ID=your-alpaca-api-key-id
APCA_API_SECRET_KEY=your-alpaca-api-secret-key
ALPACA_DATA_FEED=iex
```

Install the optional ingestion dependencies and download a date range. The quote-age threshold is required so the as-of join's staleness policy is explicit for each dataset:

```bash
pip install -r scripts/requirements-ingest.txt
python scripts/ingest_ticks.py alpaca --symbol SPY --start 2024-01-03 --end 2024-01-03 \
  --feed iex --max-quote-age-ms 1000 --output-dir data/
```

The downloader uses Alpaca's [historical stock data API](https://docs.alpaca.markets/us/docs/historical-stock-data-1) and its [trades](https://docs.alpaca.markets/us/reference/stocktrades-1), [quotes](https://docs.alpaca.markets/us/reference/stockquotes-1), and [bars](https://docs.alpaca.markets/us/reference/stockbars) endpoints. It follows every `next_page_token`, requests ascending order, and uses bounded retries for rate limits and temporary provider/network failures. A successful download writes untouched provider records to `data/raw/alpaca/<SYMBOL>/<START>_<END>/trades.jsonl` and `quotes.jsonl`, then streams a trade-enriched Arrow file to `data/<dataset-id>.arrow` and Parquet to `data/processed/alpaca/<SYMBOL>/`. Use `--include-bars --bar-timeframe 1Min` to also preserve optional bars as raw JSONL. Existing IDs are skipped; pass `--overwrite` to replace them explicitly. Raw files remain when validation fails so the issue can be examined without re-downloading.

The Arrow rows use the existing required C++ fields `timestamp_ns`, `bid`, `ask`, `last`, and `volume`; optional fields include `bid_size`, `ask_size`, `quote_timestamp_ns`, `quote_age_ns`, `event_sequence`, `symbol`, and `trade_id`. Each trade is matched to the latest quote whose timestamp is less than or equal to the trade timestamp. Missing, future-only, crossed, invalid, or over-age quotes fail the processed dataset rather than fabricating prices or silently dropping trades. Alpaca trade updates marked `canceled` or `incorrect` are excluded from processed ticks and counted in registry quality metadata; corrected trades are kept, and all update records remain in raw JSONL. `volume` is the executed trade size. Quote sizes are top-of-book snapshots, not full depth or guaranteed executable liquidity. Multiple distinct trades sharing a nanosecond retain their timestamps and receive a strictly increasing `event_sequence`; exact duplicate provider records are rejected.

`data/index.json` records provider, feed, symbol, date range, record counts, schema version, paths, and quality metadata. The `GET /api/datasets` endpoint and dashboard use that registry; choose the downloaded dataset in the Historical dataset selector before submitting a backtest. Generate the synthetic sample with `python scripts/generate_sample_data.py --large -o data/sample_spy_ticks.arrow` to keep the existing synthetic benchmark and development flow available.

The default IEX feed represents one exchange, not the consolidated US market. Alpaca documents it as roughly 2.5% of market volume and the only feed available without a data subscription; entitlements can still constrain particular requests. The initial as-of join is not a complete event-by-event quote replay and cannot reconstruct a full order book. The worker uses historical trade size as its configured participation proxy, not observed available depth. Historical results do not guarantee realistic live fills or future profitability.

For 401 errors, verify both credential names and values in the backend environment; for 403 errors, check account/feed permissions. 429 and temporary 5xx/network failures retry a bounded number of times and then report a safe provider error. For stale or missing quote failures, keep the raw JSONL and choose a quote-age threshold appropriate for the strategy and data interval. Never set these credentials in `VITE_*` frontend variables.

## 📡 API Reference

### Return and risk metrics

The equity curve starts at configured initial capital and records mark-to-market equity for each observed tick. Sharpe uses one observed tick as one return period and subtracts `RISK_FREE_RATE_PER_PERIOD`. It remains unannualized by default; set `RETURN_PERIODS_PER_YEAR` only when the dataset return frequency is known. It is not a minute-level Sharpe unless the data and configuration define minute periods.

### Health Check
```bash
curl http://localhost:8000/api/health
```
```json
{"status": "ok", "llm_provider": "groq"}
```

### Execute Backtest Strategy
```bash
curl -X POST http://localhost:8000/api/run \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "Bollinger Bands mean reversion with 2-std-dev threshold on SPY",
    "dataset_id": "sample_spy_ticks",
    "max_iterations": 2
  }'
```

---

## Benchmarking

Build the worker image through Compose or directly with `docker build -f worker/Dockerfile -t trading-swarm-worker:latest .`. Run independent NoOp and example-strategy engine measurements against an Arrow dataset:

```bash
docker run --rm --entrypoint /usr/local/bin/swarm_benchmark \
  -v "${PWD}/data:/data:ro" \
  trading-swarm-worker:latest noop /data/sample_spy_ticks.arrow 5

docker run --rm --entrypoint /usr/local/bin/swarm_benchmark \
  -v "${PWD}/data:/data:ro" \
  trading-swarm-worker:latest strategy /data/sample_spy_ticks.arrow \
  /app/strategies/example_bollinger.so 5
```

Each command runs five repetitions by default and reports aggregate engine throughput separately from run-latency percentiles. Sampled tick latency is separate from run latency. Reports include process CPU, peak RSS, CPU model, logical core count, host memory, compiler and repetitions. These are engine measurements, not end-to-end service measurements. No benchmark results are published here because they must be collected on the target hardware.

For the full API-to-result path, start the `full` Compose profile, ensure the dataset is available and the configured LLM provider is usable, then run:

```bash
python scripts/benchmark_end_to_end.py --api https://api.example.com --dataset sample_spy_ticks.arrow --repetitions 3
```

If API authentication is enabled, provide a user token via `HYPERTICK_API_TOKEN` in the shell. The script does not print the token. End-to-end timing includes LLM latency and the configured polling interval. It is separate from C++ engine throughput and does not measure server CPU or memory.

## Frontend deployment

On Vercel, set `VITE_API_BASE_URL` to the public HTTPS origin of the API (for example, `https://api.example.com`) and set `CORS_ORIGINS` on the API to the exact Vercel site origin. Do not put API credentials in `VITE_*` variables; Vite embeds those values in public browser assets. When authentication is enabled, users enter their individually provisioned bearer token in the dashboard; it is held only in the current browser session.

## Security and operational boundary

For local development, copy `.env.example` and replace its development credential placeholders. The Compose network keeps RabbitMQ, Redis and MongoDB private; only the API is published. The consumer still mounts `/var/run/docker.sock`, which grants control of the host Docker daemon. Nested compiler and execution containers have resource and privilege restrictions, but those do not remove host-level socket risk. Run the consumer on a dedicated execution VM before accepting untrusted public work. Set `AUTH_REQUIRED=true`, provision distinct user tokens in `API_TOKENS_JSON`, use strong database/broker credentials, and configure CORS before deployment. Authentication defaults off only for local development.

## 📜 License
MIT License. Architected for speed, modularity, and distributed quantitative research.

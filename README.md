# HyperTick

HyperTick is a quantitative research and backtesting application. It turns a strategy hypothesis and a registered historical dataset into a compiled C++ simulation, then reports the worker's measured results and a separate evaluator decision.

## Stack and architecture

React and TypeScript provide the dashboard. FastAPI and LangGraph manage jobs and agent steps. MongoDB stores job and dataset metadata; RabbitMQ carries strategy tasks and worker results; Redis supports iteration caching and optional state synchronization. A Python consumer compiles and runs C++20 strategies in constrained Docker containers. Arrow IPC holds the tick datasets. Alpaca ingestion is backend-only.

```mermaid
graph LR
  UI[React dashboard] <-->|REST and polling| API[FastAPI]
  API --> Graph[LangGraph Researcher and Coder]
  Graph --> Queue[RabbitMQ]
  Queue --> Consumer[Python consumer]
  Consumer --> Sandbox[Docker compile and run containers]
  Data[(Arrow IPC)] -->|read-only| Sandbox
  Sandbox --> Queue
  Queue --> Evaluator[LangGraph Evaluator]
  Evaluator --> API
  API --> Mongo[(MongoDB job and registry metadata)]
  Graph -. optional cache and sync .-> Redis[(Redis)]
  Alpaca[Alpaca API] --> Import[Backend validation and Arrow generation]
  Import --> Data
```

### Execution lifecycle

1. The dashboard submits a hypothesis and registered dataset ID. The API persists the job and starts the LangGraph workflow.
2. Researcher and Coder prepare a C++ strategy. The orchestrator publishes it to RabbitMQ.
3. A consumer verifies Docker and the configured worker image at startup, compiles the strategy in a restricted container, and runs it against the read-only Arrow dataset.
4. The consumer returns the worker result through RabbitMQ. The Evaluator checks the returned metrics against configured thresholds, and the API persists the outcome.
5. **Execution success and strategy approval are separate.** A completed run can be rejected. Negative metrics remain visible as returned.

## Start locally

Requirements: Docker Desktop using the Linux engine, Python 3.11+, Node.js and npm, and a supported LLM provider key for agent backtests.

From PowerShell at the repository root:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Set the matching LLM provider key and a supported model. Replace `<db_password>` in `MONGODB_URL` with your MongoDB Atlas database user's password; URL-encode reserved characters in the password. Ensure your Atlas network access list allows connections from this machine. For Alpaca imports, set `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY`, and `ALPACA_DATA_FEED=iex` in the backend `.env`. RabbitMQ and Redis remain on their Compose hostnames. Do not put backend credentials in `VITE_*` variables or source control.

Create the synthetic demo dataset (not included as a binary in a fresh checkout):

```powershell
python -m pip install -r scripts/requirements-ingest.txt
python scripts/generate_sample_data.py --large -o data/sample_spy_ticks.arrow
```

Start all backend services:

```powershell
docker info
docker compose --profile full up --build -d --remove-orphans
docker compose --profile full ps
Invoke-RestMethod http://localhost:8000/api/health
Invoke-RestMethod http://localhost:8000/api/ready
Invoke-RestMethod http://localhost:8000/api/datasets
```

Compose builds `trading-swarm-worker:latest` before starting the consumer. The orchestrator image packages the Alpaca data-source modules. The API mounts `./data` read/write; the consumer mounts it read-only. `/api/ready` reports component states and requires the consumer to have verified its Docker Engine and worker image and subscribed to the task queue.

In a second terminal:

```powershell
Set-Location frontend
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173). Select a dataset, submit a hypothesis, and follow the strategy research, coding, backtest, and evaluation steps. A rejected strategy is revised and rerun up to three times; the dashboard shows the final decision and latest metrics. Stop the backend with `docker compose --profile full down` (the named RabbitMQ and Redis volumes are preserved; MongoDB data lives in Atlas).

### Upload your own dataset

In **Strategy configuration**, upload a `.csv`, `.parquet`, `.pq`, or `.arrow` tick file (up to 50 MB), enter its instrument symbol, and select the unit for numeric timestamps. The file must contain `timestamp_ns`, `bid`, `ask`, `last`, and `volume` columns. Numeric timestamps are converted using the selected unit; timestamps must be ordered and unique, prices and volume must be valid, and bid cannot exceed ask. The app validates the file, converts it to Arrow IPC, adds it to the dataset selector, and selects it for the backtest. Invalid files are rejected with a validation message. CSV/Parquet/Arrow parsing dependencies are installed in the orchestrator image.

The full Compose app opens with account sign-up or login. Accounts are stored in MongoDB with scrypt password hashes; successful login returns a signed JWT session that expires after seven days. Jobs and data-import progress are scoped to the signed-in account, and dashboard selections are saved separately per account in the browser. The local Compose stack creates a signing secret in MongoDB on first use when `JWT_SECRET` is blank; set a long random `JWT_SECRET` in `.env` for deployments. Use **Use sample SPY data** in Strategy configuration to select the generated 2-million-tick synthetic example without browsing the dataset list.

## Historical market data

The Real Market Data panel checks Alpaca access on the backend and distinguishes configured credentials from verified connection. It submits an asynchronous import and displays persisted import stages. Use combined trades and quotes to create a validated, backtest-compatible Arrow dataset. Standalone trades, quotes and bars are preserved as raw JSONL and are **not** backtest inputs.

For a command-line import, install `scripts/requirements-ingest.txt` and run:

```powershell
python scripts/ingest_ticks.py alpaca --symbol SPY --start 2024-01-03 --end 2024-01-03 --feed iex --max-quote-age-ms 1000 --output-dir data/
```

The importer follows provider pagination, preserves raw trade and quote records, performs a no-look-ahead as-of quote join, applies the quote-age limit, and registers Arrow and Parquet outputs. Invalid, crossed, missing or stale quote matches fail the processed dataset while leaving raw records for inspection. The C++ worker requires `timestamp_ns`, `bid`, `ask`, `last`, and `volume`; quote sizes are top-of-book snapshots and are not order-book depth.

IEX represents one exchange, not the consolidated market. The simulator uses a simplified participation limit based on reported trade volume; it does not reproduce exchange matching, full market depth or guaranteed live fills. Historical simulation does not imply future profitability.

## Results and measurements

The dashboard displays only metrics returned by the worker. Trading metrics include return, Sharpe, drawdown, completed trades and other available trade statistics. The worker also returns tick throughput, sampled tick latency percentiles, execution duration and chart series where available.

The evaluator's `approved` decision is shown separately from execution status. A successful execution with `approved=false` is a completed backtest whose metrics did not meet the configured criteria. Sharpe remains unannualized unless `RETURN_PERIODS_PER_YEAR` reflects the dataset's actual return frequency.

Engine throughput is measured inside the C++ worker. End-to-end duration also includes LLM latency, queueing, compilation and result polling. Use the benchmark commands below on the target machine; this repository makes no fixed performance claim.

```powershell
docker run --rm --entrypoint /usr/local/bin/swarm_benchmark `
  -v "${PWD}/data:/data:ro" `
  trading-swarm-worker:latest noop /data/sample_spy_ticks.arrow 5

python scripts/benchmark_end_to_end.py --api http://localhost:8000 --dataset sample_spy_ticks --repetitions 3
```

The engine benchmark repeats a worker-only run; the API benchmark includes the full service path and an available LLM provider. Report hardware, dataset, strategy and repetitions when presenting measurements.

## Operations and security

- `GET /api/health` checks that the API process responds. `GET /api/ready` reports database, broker, consumer and worker availability. `GET /api/data-sources/alpaca/status` checks provider access without returning credentials.
- Full Compose requires signed-in accounts; API endpoints accept seven-day JWT sessions and still support configured static bearer tokens for service integrations. Set a strong `JWT_SECRET`, exact `CORS_ORIGINS`, and replace example database and broker credentials before deployment.
- The consumer mounts the host Docker socket to create isolated strategy containers. Container restrictions provide defense in depth; the socket still grants control of the host Docker daemon. Run untrusted public workloads on a dedicated execution host.
- RabbitMQ and Redis are private to the Compose network; MongoDB connections use the configured Atlas SRV URI. The optional cluster overlay scales consumers on one Docker host; it is not a multi-host scheduler.

## HTTPS deployment with Nginx

The optional `https` Compose profile builds the production frontend and serves it through Nginx. Nginx redirects HTTP to HTTPS and proxies `/api` to the orchestrator. The configured public address is `54.206.200.67`; allow inbound TCP ports 80 and 443 on the server firewall/security group.

1. On the Linux host, install Certbot 5.4 or newer. Obtain a short-lived IP certificate while port 80 is available and Nginx is stopped. Let’s Encrypt requires IP certificates to be short-lived (160 hours), so automated renewal is necessary.

   ```sh
   sudo certbot certonly --standalone --preferred-profile shortlived --ip-address 54.206.200.67
   mkdir -p certs
   sudo cp /etc/letsencrypt/live/54.206.200.67/fullchain.pem certs/fullchain.pem
   sudo cp /etc/letsencrypt/live/54.206.200.67/privkey.pem certs/privkey.pem
   ```

2. Set `CORS_ORIGINS=https://54.206.200.67` and the production secrets in `.env`. Then start the full stack and HTTPS gateway:

   ```sh
   docker compose --profile full --profile https up --build -d
   docker compose --profile full --profile https ps
   ```

3. Users can enter `http://54.206.200.67`; Nginx redirects them to `https://54.206.200.67`. Configure Certbot's renewal timer and a deploy hook to copy renewed files into `certs/` and recreate Nginx.

The Nginx deployment image is defined in [`deploy/nginx/Dockerfile`](deploy/nginx/Dockerfile), with its HTTPS and API proxy rules in [`deploy/nginx/default.conf`](deploy/nginx/default.conf). The `certs/` directory is git-ignored.

## Live interview checklist

1. Run `docker compose --profile full up --build -d --remove-orphans` and confirm all services are running with `docker compose --profile full ps`.
2. Show `/api/health`, `/api/ready`, the dataset list and Alpaca status. The Alpaca status command can be kept credential-safe:

   ```powershell
   (Invoke-RestMethod http://localhost:8000/api/data-sources/alpaca/status) |
     Select-Object status, credentials_configured, connection_verified, feed
   ```

3. In the dashboard, select synthetic data and submit a short hypothesis. Explain the Researcher ? Coder ? Compiler ? Worker ? Evaluator stages.
4. Show the worker metrics and explain execution status separately from evaluator approval. Use the real-data dataset only if import and validation completed before the demo.
5. If Alpaca or the LLM provider is unavailable, use the synthetic run and state that limitation plainly.

See [`docs/ENGINEERING_FIX_LOG.md`](docs/ENGINEERING_FIX_LOG.md) for implementation and verification history.

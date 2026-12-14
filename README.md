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

For a smaller, deterministic rising-price smoke-test dataset, generate a separate ID with:

```sh
python scripts/generate_sample_data.py -n 50000 --scenario steady_uptrend -o data/sample_spy_uptrend_50k.arrow
```

This synthetic path is designed to make a simple long-only trend-following demo easier to inspect; it is not market data and does not guarantee that an LLM-generated strategy will pass every KPI or execution limit.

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
- LLM requests have a 45-second total deadline by default (`LLM_REQUEST_TIMEOUT_SEC`); a stalled model call fails the job instead of leaving it running indefinitely.
- Full Compose requires signed-in accounts; API endpoints accept seven-day JWT sessions and still support configured static bearer tokens for service integrations. Set a strong `JWT_SECRET`, exact `CORS_ORIGINS`, and replace example database and broker credentials before deployment.
- The consumer mounts the host Docker socket to create isolated strategy containers. Container restrictions provide defense in depth; the socket still grants control of the host Docker daemon. Run untrusted public workloads on a dedicated execution host.
- RabbitMQ and Redis are private to the Compose network; MongoDB connections use the configured Atlas SRV URI. The optional cluster overlay scales consumers on one Docker host; it is not a multi-host scheduler.

## EC2 HTTPS deployment (host Nginx)

The production layout runs FastAPI, RabbitMQ, Redis, and consumers in Docker Compose. Nginx and Certbot run on the Amazon Linux EC2 host. Compose publishes only the API at `127.0.0.1:8000`; Redis and RabbitMQ have no host-published ports. Host Nginx serves the built React app from `/opt/trading-swarm/frontend/dist`, proxies `/api/` to `127.0.0.1:8000`, and uses the existing certificate for `quantai01.duckdns.org`. No certificate copy or replacement is needed. Allow inbound TCP ports 80 and 443 in the EC2 security group.

### First deployment or update

The commands below assume the repository is checked out at `/opt/trading-swarm`, the existing certificate is present, and a production `.env` is configured. Do not commit or paste `.env` secrets. Set `CORS_ORIGINS=https://quantai01.duckdns.org` in that file.

```sh
cd /opt/trading-swarm
git pull --ff-only

# Build frontend files into the host-served directory (Node runs as a one-shot container).
docker run --rm -v /opt/trading-swarm/frontend:/app -w /app node:22-alpine sh -c 'npm ci && npm run build'

# Check configuration and update the application stack. --remove-orphans removes the old
# Docker Nginx gateway from this Compose project after its service was removed.
docker compose -f docker-compose.yml -f docker-compose.cluster.yml --profile full config --quiet
docker compose -f docker-compose.yml -f docker-compose.cluster.yml --profile full \
  up --build -d --remove-orphans --scale consumer="${CONSUMER_REPLICAS:-5}"

# Install the host Nginx virtual host and renewal reload hook.
sudo install -m 0644 nginx/default.conf /etc/nginx/conf.d/default.conf
sudo install -m 0755 deploy/ec2/certbot-deploy-hook.sh \
  /etc/letsencrypt/renewal-hooks/deploy/50-hypertick-reload-nginx

# Validate app health and the host Nginx config, then start/reload the host service.
curl -fsS http://127.0.0.1:8000/api/health
sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx
```

The install replaces `/etc/nginx/conf.d/default.conf`, including the old `/etc/nginx/certs/...` paths. If `nginx -t` still reports `/etc/nginx/certs` or an `orchestrator` upstream, locate any other enabled stale copy with `sudo grep -RInE '/etc/nginx/certs|proxy_pass http://orchestrator' /etc/nginx` and disable that old HyperTick config before re-testing.

If deploying on a new Amazon Linux host, install Docker, Nginx, and Git first. Amazon Linux 2023 uses `sudo dnf install -y docker nginx git curl`; Amazon Linux 2 uses `sudo amazon-linux-extras install -y docker nginx1` and `sudo yum install -y git curl`. Enable Docker with `sudo systemctl enable --now docker`. Install Docker Compose v2 as a CLI plugin using [Docker's Linux install instructions](https://docs.docker.com/compose/install/linux/). Certbot and its existing renewal configuration should already be present as described above. `deploy/ec2/user-data.sh` automates these bootstrap steps, installs Compose if absent, and refuses to start when `.env` or the existing certificate is missing.

### Validate deployment and renewal

Run these after deployment; expected health response includes `{"status":"ok"}` (additional fields may be returned), and HTTPS/API requests should return HTTP 200:

```sh
cd /opt/trading-swarm
docker compose -f docker-compose.yml -f docker-compose.cluster.yml --profile full ps
docker compose -f docker-compose.yml -f docker-compose.cluster.yml --profile full logs --tail=100 orchestrator consumer
curl -i http://127.0.0.1:8000/api/health
sudo nginx -t
curl -I https://quantai01.duckdns.org/
curl -i https://quantai01.duckdns.org/api/health
sudo certbot renew --dry-run
```

Check the existing challenge method without changing it using `sudo grep -E '^(authenticator|webroot_path|server)' /etc/letsencrypt/renewal/quantai01.duckdns.org.conf`. The deployment leaves that renewal configuration untouched. Certbot runs the executable deploy hook in `deploy/ec2/certbot-deploy-hook.sh` after a successful renewal, which reloads host Nginx so it uses the renewed files.

The host virtual host is [`nginx/default.conf`](nginx/default.conf). The previous Docker Nginx service, Dockerfile, and certificate bind mount have been removed. Compose's internal service names, networks, API port binding, volumes, health checks, and dependencies remain unchanged.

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

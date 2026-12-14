# HyperTick Engineering Fix Log

## Baseline audit — 2026-12-13

- Branch: `main` (HEAD `fabcbf8 update ui`).
- Worktree: clean before this log was created; no user changes were present.
- Repository areas: `frontend/` (React/Vite), `orchestrator/` (FastAPI/LangGraph and brokers), `consumer/` (RabbitMQ consumer and Docker sandbox), `worker/` (C++20/Arrow engine), `shared/schemas/`, `scripts/`, `deploy/`, `docs/`.
- Read root and frontend READMEs, Compose files, Dockerfiles, Python project manifests, CMake configuration, schemas, existing CRDT test, API/graph/nodes/state, RabbitMQ and Redis code, sandbox code, C++ engine/matching/metrics/Arrow/benchmark code, and frontend app.
- Existing automated tests: one Python module (`orchestrator/tests/test_crdt.py`); no C++ test target, frontend test target, or visible GitHub Actions workflow.
- Lifecycle observed: frontend POSTs `/api/run`; FastAPI synchronously calls LangGraph; evaluator publishes a persistent task to RabbitMQ and polls the shared `backtest_results` queue using `basic_get(auto_ack=True)`; consumer compiles/runs via nested Docker and publishes result; evaluator checks KPIs and optionally writes approved strategy to MongoDB.
- Baseline configuration findings: orchestrator and consumer Compose services require profile `full`; root README uses `docker compose up -d`, which does not start profile-gated services. MongoDB has no health check/dependency for orchestrator. Compose defaults credentials and publishes infrastructure ports. Compose scratch volume is named `worker_scratch`, while sandbox configuration needs detailed validation in Phase 2.
- README performance claims (`2.2M+ ticks/sec`, `~1.15µs`, P99 `<0.3µs`) are not supported by recorded machine/repetition metadata in the repository. Current benchmark path uses NoOp and reports aggregate throughput only.
- C++ Arrow readers skip invalid batches and static-cast columns without checking type/nulls; schemas use only `timestamp_ns`.
- RabbitMQ result race is present: concurrent evaluator invocations compete on one result queue and auto-ack mismatched task IDs, permanently discarding those results.

## Progress checklist

| Phase | Status | Notes |
|---|---|---|
| 0. Repository audit and baseline | TESTED | Baseline recorded above; fixes and verification tracked in later phases. |
| 1. RabbitMQ result routing and concurrency | TESTED | Unit tests and live RabbitMQ integration tests pass for out-of-order concurrency, duplicates, unknown IDs and unacked-task redelivery. |
| 2. Docker scratch volume and worker image | TESTED | Real compiler-to-execution run confirmed shared `.cpp`/`.so` visibility and cleanup. |
| 3. Compose and deployment corrections | TESTED | Full profile and cluster configuration render; full stack started with healthy infrastructure and API. |
| 4. Redis and CRDT synchronization | TESTED | Single-node writes are disabled by default; Redis Streams, atomic updates and integration tests pass. |
| 5. C++ order matching and execution correctness | TESTED | CTest order-matching regression suite passes in the worker image build. |
| 6. Equity curve and financial metrics | TESTED | Initial equity, manual drawdown, period Sharpe and SIMD/scalar tests pass. |
| 7. Benchmark accuracy and performance claims | TESTED | Engine benchmark builds; end-to-end runner added; unsupported published figures removed. |
| 8. Researcher, Coder and Evaluator | TESTED | Failure paths and prompt/hypothesis propagation covered by mocked node tests. |
| 9. Docker sandbox security | TESTED | Consumer image builds and sandbox path-validation regression passes; runtime security options are applied to compiler and worker containers. |
| 10. Market-data ingestion and Arrow | TESTED | Python ingestion cases pass; strict Arrow loader compiles and C++ tests pass. |
| 11. FastAPI and job lifecycle | TESTED | Job lifecycle, auth helpers and failure redaction tested; live API submission needs configured LLM credentials. |
| 12. Frontend and deployment configuration | TESTED | Frontend lint/build and Compose configuration validation pass. |
| 13. Authentication and operational reliability | TESTED | Token, fail-closed, ownership and rate/quota paths implemented; secret-bearing `.env` remains local and untouched. |
| 14. Automated testing and CI/CD | IMPLEMENTED | GitHub Actions workflow added; its jobs require execution by GitHub Actions. |

## Issue records

### Phase 0 — Baseline audit
- **Identified bug:** Startup docs omit the `full` profile even though the API and consumer are profile-gated.
- **Affected components:** `README.md`, `docker-compose.yml`.
- **Root cause:** Compose profile behavior and README command disagree.
- **Proposed fix:** Correct deployment documentation during Phase 3 after validating Compose configurations.
- **Test cases:** `docker compose config` and cluster configuration validation.
- **Verification result:** Audit only; Compose validation is pending Phase 3.
- **Remaining limitation:** No source code has been changed yet.

### Phase 1 — RabbitMQ result routing
- **Identified bug:** A waiter can consume and acknowledge another task's result, then discard it.
- **Affected components:** Orchestrator RabbitMQ broker/evaluator; consumer result publisher.
- **Root cause:** All requests poll one shared result queue with auto-ack and correlate only after removal.
- **Proposed fix:** Use task-correlated RabbitMQ routing/queues with acknowledgement and bounded expiry/cleanup; preserve safe behavior for duplicate and unknown results.
- **Test cases:** Single, simultaneous, out-of-order, duplicate, unknown task, worker-failure and expiry behavior.
- **Verification result:** Confirmed by code inspection; regression tests and implementation pending.
- **Remaining limitation:** Durable task recovery and production broker integration need verification.

- **Status:** TESTED.
- **Changes:** `orchestrator/src/swarm_orchestrator/broker/rabbitmq.py`, `orchestrator/src/swarm_orchestrator/nodes/evaluator.py`, `consumer/src/swarm_consumer/main.py`, `shared/schemas/backtest_task.json`, `orchestrator/tests/test_rabbitmq_routing.py`.
- **Solution implemented:** Each execution attempt receives a random durable reply queue declared before task publish. The task carries `reply_to`; the consumer validates the queue namespace and publishes to that queue with publisher confirms and mandatory routing. The orchestrator enables confirms for task publication, polls only its reply queue, validates task ID, and manually acknowledges valid or safely rejected messages. Result queues expire after 24 hours, covering orphan cleanup and late results. Worker task deliveries are acknowledged only after result publication; transient handler/broker errors are requeued, while malformed tasks are rejected. Sandbox exceptions become explicit `runtime_error` results.
- **Regression coverage:** unique/validated reply queues, out-of-order results remaining isolated, mismatched and duplicate deliveries, and timeout behavior.
- **Verification:** `python -m unittest discover -s orchestrator\\tests -v` — 4 passed; `python -m compileall -q orchestrator\\src consumer\\src orchestrator\\tests` — passed; task JSON schema parsed; `git diff --check` — passed.
- **Live verification:** Started the repository RabbitMQ service and ran `RABBITMQ_URL=amqp://swarm:swarm_secret@localhost:5672/ python -m unittest discover -s orchestrator\\tests -v` — all 7 unit and integration tests passed. The integration tests cover two per-request queues with out-of-order results, duplicate/unknown results, and broker redelivery of an unacknowledged task after channel close.
- **Remaining concerns:** The integration test does not simulate RabbitMQ process restart. The current API still blocks during graph execution; addressed separately in Phase 11. Results are held in per-attempt RabbitMQ queues rather than a durable job database; full job persistence is Phase 11.

### Phase 2 — Docker scratch volume and worker image
- **Identified bug:** Sandbox nested containers mount the literal `quantai_worker_scratch`, while Compose created the implicit project-scoped volume `quantai_worker_scratch` only because this checkout's project name happens to be `quantai`; changing the project name can silently break it.
- **Affected components:** `consumer/src/swarm_consumer/config.py`, `consumer/src/swarm_consumer/sandbox.py`, `docker-compose.yml`.
- **Root cause:** Volume naming depended on Compose's inferred project name and the Python code's hardcoded volume name. The compiler also called `g++`, while the runtime image only installed `g++-13`.
- **Changes:** Added shared `WORKER_SCRATCH_VOLUME` and `WORKER_SCRATCH_DIR` settings; gave the Compose volume explicit name `hypertick_worker_scratch`; nested compiler/execution mounts now use the configured name; consumer verifies its mounted volume identity and verifies the compiler produced a non-empty `.so`; compilation now invokes `g++-13`.
- **Test cases:** Render Compose with base and cluster files; confirm consumer and nested workers use the same explicit volume; compile strategy and verify `.cpp` and `.so` visibility in actual containers.
- **Verification result:** `docker compose --profile full config` and cluster equivalent both render `hypertick_worker_scratch` and `/tmp/swarm_workers`. Built `trading-swarm-worker:phase2` from `worker/Dockerfile`, built the consumer, and ran `SandboxRunner` in the actual consumer container against a temporary 100-tick Arrow dataset. Compilation and execution succeeded (`ticks_processed=100`), proving the source and shared library were visible across both nested containers. The scratch directory was empty after completion. Python `compileall` and `git diff --check` passed.
- **Remaining limitation:** Scratch volume visibility and reproducible image build are verified on Docker Desktop Linux. The Compose deployment defects in Phase 3 remain outstanding.

### Phase 3 — Compose and deployment corrections
- **Identified bugs:** The root README omitted `--profile full`, the worker image was not built by Compose before consumer startup, the API did not wait for MongoDB, MongoDB had no health check, and EC2 bootstrap skipped the profile and did not start the orchestrator. The cluster overlay description implied multi-host scheduling although Compose scale runs on one host.
- **Affected components:** `docker-compose.yml`, `docker-compose.cluster.yml`, `deploy/ec2/user-data.sh`, `README.md`.
- **Root cause:** Profile-gated services and build/dependency ordering were not reflected in deployment commands; some service health/restart behavior was unspecified.
- **Changes:** Added a worker-image build prerequisite; added MongoDB and API health checks, MongoDB readiness dependency, and restart policies; corrected root and EC2 startup commands; documented full-profile startup and single-host scaling limits.
- **Test cases:** Base/cluster Compose parse; full-profile dependency startup; worker image build ordering; service health; startup docs and bootstrap syntax.
- **Verification result:** `docker compose --profile full config -q` and cluster equivalent passed. Started `docker compose --profile full up --build -d`; worker builder exited successfully before consumer startup; RabbitMQ, Redis, MongoDB and API became healthy; `/api/health` returned `status=ok`. `git diff --check` passed.
- **Remaining limitation:** EC2 bootstrap was not run on an EC2 host. Compose still publishes infrastructure ports and uses fixed/default service credentials; public deployment remains unsafe and is addressed in Phase 13.

### Phase 4 — Redis and CRDT synchronization
- **Identified bugs:** Redis Pub/Sub lost updates published before subscription; `subscribe_sync` could block indefinitely; Redis read-modify-write was non-atomic; CRDT storage was used even when synchronization was disabled; scaled instances could share a configured node ID.
- **Affected components:** `orchestrator/src/swarm_orchestrator/broker/crdt_state.py`, orchestrator Researcher/Coder/Evaluator nodes, Compose CRDT configuration, `.env.example`, README, CRDT tests.
- **Root cause:** One-shot Pub/Sub and unchecked read/set sequences; sync configuration only gated publishing/subscription, not writes; static default node identity.
- **Changes:** Single-node flow now skips CRDT writes and uses the existing graph state/iteration cache. Multi-node sync uses retained Redis Streams (bounded to 10,000 entries and 24 hours), bounded reads, socket timeouts, atomic WATCH/MULTI read-modify-write with bounded jittered conflict retries, and a stable per-process default node identity. Cluster Compose leaves the identity empty unless explicitly configured uniquely.
- **Test cases:** publish before subscribe, disconnect and catch up, Redis unavailable, concurrent writers, bounded timeout, convergence, and CRDT merge semantics.
- **Verification result:** With live Compose Redis and RabbitMQ, `python -m unittest discover -s orchestrator\\tests -v` — all 18 tests passed; `compileall` and `git diff --check` passed. Concurrent test preserved 40 OR-set entries and the GCounter value; two replicas converged after exchanging stream updates.
- **Remaining limitation:** Streams expire after 24 hours and retain at most 10,000 events; older disconnected peers cannot recover updates beyond that retention window. Redis outage fails sync operations explicitly within configured socket bounds rather than silently continuing.

### Phase 5 — C++ order matching and execution correctness
- **Identified bugs:** Every order filled in full without liquidity limits; limit slippage could exceed the specified limit; order sequence metadata did not control any defined lifecycle; no partial fills, cancellation, expiry, buying-power validation or position cap existed.
- **Affected components:** `worker/include/StrategyInterface.hpp`, `worker/include/OrderMatchingSimulator.hpp`, `worker/src/OrderMatchingSimulator.cpp`, `worker/include/BacktestEngine.hpp`, `worker/src/BacktestEngine.cpp`, CMake and worker Docker build.
- **Root cause:** Signals were treated as unconditional fills with no persistent order state or account constraints.
- **Changes:** Added order IDs, cancel signals, expiry timestamps and order-status callbacks; pending limit orders retain FIFO arrival order; market orders execute only on the current tick and cancel any remainder; limit prices cap slippage; fills are capped to a configurable 10% default participation in reported tick volume, cash buying power and a configurable max long position; short sales are rejected by the long-only model; duplicate IDs, invalid quantities/prices/types are rejected; cash, average cost and realized P&L update on each fill.
- **Liquidity/data assumption:** `Tick.volume` is total reported volume, not book depth. The engine uses an explicit simplified participation fraction and does not claim order-book depth or price-time priority.
- **Test cases:** Market buy/sell, limit price bounds, liquidity partials, resting limit remainder, FIFO allocation, cancel, expiry, invalid price, duplicate ID, cash cap, position cap, and commission-aware realized P&L.
- **Verification result:** Built `trading-swarm-worker:phase5`; Docker build compiled worker and test target and ran `ctest --test-dir build --output-on-failure` — 1/1 CTest passed. The final C++ build completed under C++20.
- **Remaining limitation:** Long-only trading is intentional; no short margin model, market depth, or true price-time queue simulation is implemented. CTest contains one executable grouping these matching cases.

### Phase 6 — Equity curve and financial metrics
- **Identified bugs:** The equity curve omitted starting capital; this understated the initial drawdown baseline. Sharpe annualization hardcoded minute bars despite tick-level returns; risk-free rate was ignored; invalid and zero-variance cases were not explicitly bounded.
- **Affected components:** `worker/include/SimdMetrics.hpp`, `worker/include/BacktestEngine.hpp`, `worker/src/BacktestEngine.cpp`, `worker/src/OrderMatchingSimulator.cpp`, C++ metric tests, task/config propagation and README.
- **Root cause:** Metric logic assumed a fixed frequency and only recorded equity after processing ticks.
- **Changes:** Initial cash is the first equity observation; every observed tick contributes a periodic return. Sharpe subtracts an explicitly configured per-period risk-free rate, remains unannualized by default, and annualizes only from configured `return_periods_per_year`. Metrics return finite zeros for empty, invalid or zero-variance inputs. Return-frequency and risk-free settings pass from orchestrator settings through task metadata and the sandbox CLI. Drawdown always evaluates the full equity curve.
- **Test cases:** Initial equity, manually calculated 100k → 110k → 90k → 105k drawdown (18.1818%), excess-return Sharpe and configured annualization, empty/zero variance/non-finite inputs, and SIMD versus scalar sum/variance/Sharpe tolerance.
- **Verification result:** `docker build -f worker/Dockerfile -t trading-swarm-worker:phase6 .` compiled in C++20 and ran CTest — 2/2 passed (`order_matching`, `metrics`).
- **Remaining limitation:** Tick observations are irregular; annualized Sharpe is only meaningful when operators set `RETURN_PERIODS_PER_YEAR` for the dataset's actual return frequency. Zero means report unannualized Sharpe.

### Phases 7–14 — Benchmarks, workflow, boundary security, API and CI

- **Phase 7 — Benchmark accuracy:** Replaced unsupported fixed throughput claims with reproducible NoOp and example-strategy benchmark commands and explicit hardware/repetition/latency measurements. Added an API-to-job benchmark runner. `docker build -f worker/Dockerfile -t trading-swarm-worker:final .` passed, including CTest 2/2. End-to-end service measurements were not run because that requires valid configured LLM credentials and a selected deployment dataset.
- **Phase 8 — Researcher/Coder/Evaluator:** Added validated hypothesis fields and explicit workflow failure states; removed unrelated hardcoded strategy fallback; propagate the original prompt, hypothesis and reflection feedback; bound evaluation criteria and make approved strategy persistence idempotent. Mocked node regressions pass in the 26-test orchestrator run.
- **Phase 9 — Sandbox:** Validate dataset identifiers and path resolution; bound compilation and execution time; apply non-root UID, no network, read-only root, dropped capabilities, no-new-privileges, CPU/memory/PID limits and restricted temporary storage. Consumer Docker image built successfully; the sandbox invalid-ID regression passed in that image. The host Docker socket still grants host-level control, so this is defense in depth rather than a VM boundary.
- **Phase 10 — Data and Arrow:** Normalize timestamp units only when explicit for numeric data; reject missing/null/invalid values, duplicate or unordered timestamps, and malformed quotes. C++ Arrow readers now fail explicitly on invalid schemas/batches and preserve batch ownership. Ingestion tests pass (4/4); worker image build and CTest pass (2/2).
- **Phase 11 — API lifecycle:** Added asynchronous persisted job submission/status endpoints, restart reconciliation, readiness checks and bounded legacy behavior. Failure responses are generic, and job results omit prompts, source and compiler output. Auth and failure-redaction regression checks pass. Full live job execution was not run because it invokes configured LLM providers.
- **Phase 12 — Frontend:** Added async job polling/restoration, completion and failure states, session-only user bearer token entry, configurable API origin and Vite development proxy. `npm run lint` and `npm run build` passed.
- **Phase 13 — Operations/security:** Added per-user token authentication, owner-scoped jobs, body/prompt bounds, Redis rate limits, Mongo daily quotas, private infrastructure ports and required Compose credentials. README covers Vercel origin/CORS setup and Docker socket trust boundary. The ignored local `.env` was not edited; rotate any real credentials stored there before deploying.
- **Phase 14 — CI:** Added GitHub Actions jobs for Python unit/integration tests with RabbitMQ and Redis, C++ Docker build/CTest, frontend lint/build, and base/cluster Compose validation. Both Compose configurations validated locally with test-only environment values. The hosted Actions workflow itself has not run in this workspace.
- **Final local verification:** 26 orchestrator tests passed with live RabbitMQ and Redis; 4 ingestion tests passed; consumer sandbox validation passed in its Docker image; frontend lint/build passed; worker Docker build and 2 CTest targets passed; base/cluster Compose validation, Python compileall and `git diff --check` passed. End-to-end API execution with a live LLM and hosted GitHub Actions remain deployment-environment checks.

## Alpaca historical data integration — 2026-12-13

| Requested phase | Status | Verification |
|---|---|---|
| 1. Repository inspection and baseline | TESTED | Inspected ingestion, generator, C++ Arrow contract, API, frontend, Compose, registry and existing tests. Confirmed `data/index.json` was absent. |
| 2–3. Alpaca client and pagination | TESTED | Mocked tests cover trade, quote and bar pagination, tokens, UTC bounds, feed and service errors. |
| 4. Raw data storage | TESTED | Mock integration writes separate provider-record JSONL files; source records are retained on join validation failures. |
| 5–6. Timestamp validation and as-of join | TESTED | Nanosecond precision, no look-ahead, age bounds, quote/trade validation and trade update handling are covered. |
| 7. Arrow and Parquet generation | TESTED | Schema, values, counts and Parquet round-trip checked; generated Arrow was opened by C++ `ColumnarTickStore`. |
| 8. Dataset registry | TESTED | Provider metadata, synthetic distinction, output collision policy and registry lookup covered. |
| 9. C++ schema compatibility | TESTED | Optional enrichment fields retain the required five-column contract; same-nanosecond trades require increasing `event_sequence`; CTest 3/3 passed. |
| 10. API and frontend selection | TESTED | `/api/datasets`, registration enforcement and selected ID scheduling tested; frontend lint/build passed. |
| 11. Automated tests | TESTED | Script tests (18/18) and orchestrator tests (29/29, live RabbitMQ/Redis) passed. |
| 12. Documentation and final validation | TESTED | README and `.env.example` updated; compileall, Compose validation and `git diff --check` passed. |

- **Files changed for this integration:** `.env.example`, `.gitignore`, `README.md`, `docker-compose.yml`, `data/index.json`, `frontend/src/App.tsx`, `orchestrator/src/swarm_orchestrator/api.py`, `orchestrator/tests/test_datasets.py`, `scripts/data_sources/alpaca_client.py`, `scripts/data_sources/alpaca_pipeline.py`, `scripts/ingest_ticks.py`, `scripts/generate_sample_data.py`, `scripts/requirements-ingest.txt`, `scripts/tests/test_alpaca_client.py`, `scripts/tests/test_alpaca_pipeline.py`, `scripts/tests/test_existing_ingestion.py`, `worker/CMakeLists.txt`, `worker/src/ColumnarTickStore.cpp`, and `worker/tests/test_columnar_tick_store.cpp`.
- **API configuration:** Reads `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` from process environment or root `.env`; defaults feed to `iex`; redirects are disabled so provider headers cannot be forwarded elsewhere. No `.env` values were displayed or changed.
- **Live verification after credentials became available:** Authenticated against Alpaca's IEX feed and downloaded a one-minute SPY sample into a temporary directory: 45 trades, 5,442 quotes, 45 enriched Arrow records. The generated Arrow file passed the C++ `ColumnarTickStore` reader. Temporary data was removed; no registry or repository dataset was changed.
- **Remaining limit:** A full LangGraph strategy backtest was not run; it requires an available LLM provider and would execute a full strategy workflow. The live data download, enrichment and C++ read path are verified.

## Full workflow dry run — 2026-12-13

- **Setup:** Used the registered 2,000,000-tick synthetic SPY Arrow dataset and the configured Groq provider. The `.env` file was read but not modified. The configured Groq model had been retired; the dry run used `openai/gpt-oss-120b` as a process-only model override.
- **Issues found and fixed:** Clarified the researcher response JSON shape and C++ interface requirements; relaxed the C++ contract check to accept equivalent whitespace/namespace formatting and added up to three bounded code-generation attempts when the contract check fails. Added the missing `elapsed_ms` field to the C++ worker JSON metrics, which the evaluator requires.
- **Build and service checks:** Rebuilt the orchestrator and worker images. Docker worker image build, including C++ tests, passed. Orchestrator `/api/health` and `/api/ready` returned healthy; consumer, MongoDB, Redis and RabbitMQ were running.
- **End-to-end result:** Submitted and polled a real `/api/backtests` job through researcher, coder, sandbox compile, worker execution and evaluation. Terminal status was `completed`, outcome `success`; all 2,000,000 ticks were processed in about 582 ms. Metrics included 21,659 completed trades, -99.8967% total return and 99.8968% maximum drawdown. Evaluation correctly left the strategy unapproved.
- **Limit:** The dataset is synthetic, and the generated strategy’s poor performance is only a workflow check, not a market-performance assessment. The `.env` still has the retired Groq model configured; future launches need a supported model value.

## Real market data research and backtesting dashboard — 2026-12-13

- **Dashboard:** Reworked the existing React app into strategy configuration, real/synthetic data management, dataset library/details/preview, workflow monitoring, and results analytics sections. Added Alpaca feed and data type selection, validated date/timeframe/quote-age inputs, import job polling with persisted stage events, and separate execution/evaluation status indicators. Alpaca credentials remain backend-only.
- **API and import pipeline:** Added backend-only Alpaca connectivity verification, asynchronous owner-scoped import jobs, safe status/error responses, dataset library/details and bounded previews. Combined trades and quotes continue through validation, UTC normalization, as-of enrichment and Arrow generation. Standalone trades, quotes and bars are retained as raw JSONL and marked not backtest compatible.
- **Worker analytics:** Added realized trade P&L and worker-derived performance fields, sampled equity/drawdown/cumulative-return series, P&L histogram and UTC daily returns. The dashboard omits unavailable optional trading metrics; execution latency percentiles are labeled separately from strategy performance.
- **Documentation:** README now documents dashboard endpoints, dataset compatibility, status semantics and startup commands. No `.env` values were included in documentation or API responses.
- **Verification:** Frontend lint and production build passed (Vite reports the main JS chunk exceeds 500 kB). Script ingestion/data-source tests passed 20/20; orchestrator tests passed 36 with 9 live Redis/RabbitMQ integration tests skipped because their test URLs were not configured; consumer sandbox test passed 1/1 in its image. Rebuilt orchestrator and consumer images and recreated both services. Live `/api/health` and `/api/ready` returned `ok` and `ready`; Alpaca status returned credentials configured and connection verified. A live synthetic API backtest completed successfully through researcher, coder, compiler, worker and evaluator, processed 2,000,000 ticks, and returned 500 equity points, six P&L buckets, 24 daily return buckets, throughput and p50/p95/p99 latency. Evaluation returned `approved=false`, displayed separately from successful execution.
- **Limits:** No real historical import was started through the new API during this verification because the endpoint requests whole date ranges and may download a large quote set. Real Alpaca authentication was verified live, and the earlier one-minute direct ingestion smoke test remains recorded above; import API stage behavior is covered by mocked tests. The end-to-end backtest used synthetic data. Redis/RabbitMQ integration tests were not rerun against live endpoints in this run.

## Final pre-interview stabilization and demo readiness — 2026-12-13

- **Configuration audit:** Checked all orchestrator `settings.FIELD` references against the typed Pydantic settings model; all 25 referenced fields exist. Added the existing `MAX_ITERATIONS` and `BACKTEST_TIMEOUT_SEC` overrides to `.env.example`.
- **Container packaging:** Changed the orchestrator build context to the repository root and copied the Alpaca client/pipeline into the image. Added `.dockerignore` rules to keep local credentials, generated data, and development artifacts out of build context; removed the host scripts mount. Rebuilt image import checks passed for the Alpaca modules and PyArrow.
- **Worker startup:** Consumer now verifies Docker Engine access and the configured worker image before subscribing to RabbitMQ. Compose consumer health check and full-profile startup ordering are configured. Rebuilt full stack logs confirmed verification before queue subscription.
- **Readiness and dashboard:** `/api/ready` reports API, MongoDB, Redis, RabbitMQ, consumer, and worker availability and returns 503 unless all are ready. The dashboard polls health/readiness and Alpaca connection status and displays their current states. Live `/api/health` returned `ok`; `/api/ready` returned `ready` with every component available.
- **Workflow robustness:** Researcher makes one bounded correction attempt for invalid response schemas and reports provider failures without leaking raw provider error text. Fixed an auth test to stub the graph stream correctly. The synthetic and real-data UI-style backtests both completed through researcher, coder, compiler, worker, and evaluator. Synthetic execution processed 2,000,000 ticks; real Alpaca SPY IEX execution processed 45 enriched ticks. Both evaluations correctly returned `approved=false`; the real sample had zero completed trades, so it is a pipeline demonstration rather than a performance claim.
- **Documentation:** Replaced stale README content with setup, startup, architecture, workflow, data, benchmark, limits, and demo steps. `.env` values were not shown or changed. The local `data/index.json` and Alpaca demo sample are retained for local demonstration.
- **Verification:** Compose full-profile config passed; `git diff --check` passed; scripts tests passed 20/20; orchestrator unit run passed 40 tests with 9 live integration tests skipped when test URLs were not configured; consumer image tests passed 3/3; worker CTest passed 3/3; frontend lint/build passed (Vite still warns that the main JS chunk exceeds 500 kB). Full Compose services were healthy, including consumer, and live readiness reported every component available. A separate live orchestrator integration run could not be confirmed after its exec session ended; host test results and live API/stack checks are recorded above.

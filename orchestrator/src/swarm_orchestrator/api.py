"""FastAPI endpoints for asynchronous, persistent backtest jobs."""

from __future__ import annotations

import logging
import hmac
import base64
import hashlib
import json
import math
import os
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import pika
import redis
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError

from swarm_orchestrator.config import Settings
from swarm_orchestrator.graph import build_graph

logger = logging.getLogger(__name__)
settings = Settings()
graph = build_graph(settings)
mongo_client = MongoClient(settings.mongodb_url, serverSelectionTimeoutMS=2_000)
DATA_DIR = Path(os.getenv("DATA_DIR", "data")).resolve()
IMPORT_STAGES = {
    "QUEUED", "DOWNLOADING_TRADES", "DOWNLOADING_QUOTES", "DOWNLOADING_BARS",
    "VALIDATING", "NORMALIZING", "GENERATING_ARROW", "REGISTERING", "COMPLETED", "FAILED",
}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def jobs_collection():
    database = mongo_client.get_default_database()
    if database is None:
        raise RuntimeError("MongoDB URL must include a database name")
    return database.backtest_jobs


def auth_database():
    database = mongo_client.get_default_database()
    if database is None:
        raise HTTPException(status_code=503, detail={"message": "Account service is temporarily unavailable."})
    return database


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _jwt_secret() -> bytes:
    configured = os.getenv("JWT_SECRET", "").strip()
    if configured:
        return configured.encode("utf-8")
    # Keep locally generated signing keys stable across API restarts without
    # requiring the user to create a separate secret for a local demo.
    database = auth_database()
    record = database.app_secrets.find_one_and_update(
        {"_id": "jwt-signing-key"},
        {"$setOnInsert": {"value": secrets.token_urlsafe(48)}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return record["value"].encode("utf-8")


def _create_jwt(user: dict[str, Any]) -> str:
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url(json.dumps({
        "sub": str(user["_id"]), "email": user["email"], "name": user["name"],
        "iat": now, "exp": now + 7 * 24 * 60 * 60,
    }, separators=(",", ":")).encode())
    signing_input = f"{header}.{payload}".encode("ascii")
    signature = hmac.new(_jwt_secret(), signing_input, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url(signature)}"


def _decode_jwt(token: str) -> dict[str, Any] | None:
    try:
        header, payload, signature = token.split(".")
        signing_input = f"{header}.{payload}".encode("ascii")
        header_data = json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)))
        if header_data != {"alg": "HS256", "typ": "JWT"}:
            return None
        expected = _b64url(hmac.new(_jwt_secret(), signing_input, hashlib.sha256).digest())
        if not hmac.compare_digest(expected, signature):
            return None
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if not isinstance(claims, dict):
            return None
        if not isinstance(claims.get("sub"), str) or int(claims.get("exp", 0)) <= int(time.time()):
            return None
        return claims
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${_b64url(salt)}${_b64url(digest)}"


def _password_matches(password: str, encoded: str) -> bool:
    try:
        algorithm, salt_text, digest_text = encoded.split("$")
        if algorithm != "scrypt":
            return False
        salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
        expected = base64.urlsafe_b64decode(digest_text + "=" * (-len(digest_text) % 4))
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def _public_user(user: dict[str, Any]) -> dict[str, str]:
    return {"user_id": str(user["_id"]), "name": user["name"], "email": user["email"]}


def authenticated_user(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    if not settings.auth_required and not authorization:
        return "local"
    scheme, _, supplied = authorization.partition(" ")
    if scheme.lower() == "bearer" and supplied:
        claims = _decode_jwt(supplied)
        if claims:
            user = auth_database().users.find_one({"_id": claims["sub"]}, {"_id": 1})
            if user:
                return str(user["_id"])
    try:
        configured = json.loads(settings.api_tokens_json)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=503, detail={"code": "auth_misconfigured", "message": "Authentication is unavailable"}) from exc
    if not isinstance(configured, dict) or not configured:
        raise HTTPException(status_code=503, detail={"code": "auth_misconfigured", "message": "Authentication is unavailable"})
    if scheme.lower() != "bearer" or not supplied:
        raise HTTPException(status_code=401, detail={"code": "authentication_required", "message": "Authentication required"})
    for user_id, token in configured.items():
        if isinstance(user_id, str) and isinstance(token, str) and hmac.compare_digest(token, supplied):
            return user_id
    raise HTTPException(status_code=401, detail={"code": "invalid_credentials", "message": "Invalid credentials"})


def enforce_submission_limits(user_id: str, request_body_bytes: int) -> None:
    if request_body_bytes > settings.max_request_body_bytes:
        raise HTTPException(status_code=413, detail={"code": "request_too_large", "message": "Request body is too large"})
    daily_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        daily_jobs = jobs_collection().count_documents({"owner_id": user_id, "created_at": {"$gte": daily_start}})
    except Exception as exc:
        raise HTTPException(status_code=503, detail={"code": "job_store_unavailable", "message": "Job service is temporarily unavailable"}) from exc
    if daily_jobs >= settings.max_jobs_per_user_per_day:
        raise HTTPException(status_code=429, detail={"code": "job_quota_exceeded", "message": "Daily backtest quota exceeded"})
    limiter = redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1)
    try:
        key = f"api:rate:{user_id}:{int(datetime.now(timezone.utc).timestamp()) // 60}"
        count = limiter.incr(key)
        if count == 1:
            limiter.expire(key, 120)
        if count > 30:
            raise HTTPException(status_code=429, detail={"code": "rate_limited", "message": "Too many requests"})
    except redis.RedisError as exc:
        raise HTTPException(status_code=503, detail={"code": "rate_limiter_unavailable", "message": "Submission service is temporarily unavailable"}) from exc
    finally:
        limiter.close()


class RunRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    prompt: str = Field(min_length=1, max_length=20_000)
    dataset_id: str = Field(default="sample_spy_ticks.arrow", min_length=1, max_length=128)
    max_iterations: int | None = Field(default=None, ge=1, le=3)


class SignupRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str = Field(min_length=2, max_length=80)
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=10, max_length=128)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Enter your name.")
        return value.strip()

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        value = value.lower().strip()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Enter a valid email address.")
        return value


class LoginRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.lower().strip()


class AlpacaImportRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    symbol: str = Field(min_length=1, max_length=20)
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    feed: Literal["iex", "sip", "boats", "otc"] = "iex"
    data_types: list[Literal["trades", "quotes", "bars", "combined"]] = Field(min_length=1, max_length=3)
    timeframe: str = Field(default="1Min", max_length=16)
    max_quote_age_ms: float = Field(default=1_000, ge=0, le=86_400_000)
    overwrite: bool = False

    @field_validator("symbol")
    @classmethod
    def validate_symbol(cls, value: str) -> str:
        normalized = value.upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,19}", normalized):
            raise ValueError("Symbol must contain only supported ticker characters")
        return normalized

    @field_validator("data_types")
    @classmethod
    def validate_types(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("Duplicate data types are not allowed")
        if "combined" in value and len(value) != 1:
            raise ValueError("combined cannot be combined with separate data type selections")
        return value

    @field_validator("timeframe")
    @classmethod
    def validate_timeframe(cls, value: str) -> str:
        if value not in {"1Min", "5Min", "15Min", "30Min", "1Hour", "1Day"}:
            raise ValueError("Unsupported bar timeframe")
        return value

    @field_validator("max_quote_age_ms")
    @classmethod
    def validate_quote_age(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Maximum quote age must be finite")
        return value

    @model_validator(mode="after")
    def validate_date_range(self):
        from scripts.data_sources.alpaca_client import parse_utc_bound

        start = parse_utc_bound(self.start_date)
        requested_end = parse_utc_bound(self.end_date)
        end = parse_utc_bound(self.end_date, end_of_date=True)
        if start > requested_end:
            raise ValueError("Start date must not be later than end date")
        if requested_end > datetime.now(timezone.utc):
            raise ValueError("End date cannot be in the future")
        max_days = 366 if self.data_types == ["bars"] else 31
        if end - start > timedelta(days=max_days):
            raise ValueError(f"This data type supports import ranges up to {max_days} days")
        return self


class RunResponse(BaseModel):
    task_id: str = ""
    iteration: int = 0
    max_iterations: int = 3
    user_prompt: str = ""
    dataset_id: str = ""
    hypothesis: str = ""
    strategy_source: str = ""
    outcome: str = ""
    reflection_notes: str = ""
    iteration_log: list[str] = Field(default_factory=list)
    approved: bool = False


def registered_datasets(data_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return registered datasets whose Arrow file is present under DATA_DIR."""
    data_dir = data_dir or DATA_DIR
    registry_path = data_dir / "index.json"
    if not registry_path.exists():
        return []
    try:
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.exception("Could not read dataset registry")
        raise HTTPException(status_code=503, detail={"code": "dataset_registry_unavailable", "message": "Dataset registry is unavailable"}) from exc
    if not isinstance(registry, dict):
        raise HTTPException(status_code=503, detail={"code": "dataset_registry_invalid", "message": "Dataset registry is invalid"})
    datasets = []
    for dataset_id, metadata in registry.items():
        if not isinstance(dataset_id, str) or not isinstance(metadata, dict):
            continue
        relative = metadata.get("output_path") or f"{dataset_id}.arrow"
        candidate = (data_dir / str(relative)).resolve()
        if candidate.parent != data_dir or candidate.suffix != ".arrow" or not candidate.is_file():
            continue
        datasets.append({**metadata, "dataset_id": dataset_id, "output_path": candidate.name})
    return sorted(datasets, key=lambda item: item["dataset_id"])


def require_registered_dataset(dataset_id: str, user_id: str = "local") -> None:
    clean_id = dataset_id[:-6] if dataset_id.endswith(".arrow") else dataset_id
    item = next((item for item in registered_datasets() if item["dataset_id"] == clean_id), None)
    if item is None or not _dataset_is_visible(item, user_id):
        raise HTTPException(status_code=404, detail={"code": "dataset_not_found", "message": "Dataset is not registered or its Arrow file is missing"})


def _dataset_is_visible(item: dict[str, Any], user_id: str) -> bool:
    return item.get("source") != "user_upload" or item.get("owner_id") == user_id


def _public_dataset(item: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in item.items() if key != "owner_id"}


def dataset_library() -> list[dict[str, Any]]:
    registry_path = DATA_DIR / "index.json"
    if not registry_path.exists():
        return []
    try:
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=503, detail={"code": "dataset_registry_unavailable", "message": "Dataset registry is unavailable"}) from exc
    if not isinstance(registry, dict):
        raise HTTPException(status_code=503, detail={"code": "dataset_registry_invalid", "message": "Dataset registry is invalid"})
    compatible_ids = {item["dataset_id"] for item in registered_datasets()}
    library = []
    for dataset_id, metadata in registry.items():
        if not isinstance(dataset_id, str) or not isinstance(metadata, dict):
            continue
        item = dict(metadata)
        item["dataset_id"] = dataset_id
        item["backtest_compatible"] = dataset_id in compatible_ids
        item.setdefault("status", "ready" if item["backtest_compatible"] else "raw_import_complete")
        item.pop("arrow_path", None)
        item.pop("parquet_path", None)
        library.append(item)
    return sorted(library, key=lambda item: item["dataset_id"])


def _import_collection():
    database = mongo_client.get_default_database()
    if database is None:
        raise RuntimeError("MongoDB URL must include a database name")
    return database.dataset_import_jobs


def _set_import_stage(job_id: str, stage: str, **fields) -> None:
    collection = _import_collection()
    now = now_utc()
    collection.update_one(
        {"job_id": job_id},
        {
            "$set": {"stage": stage, "status": "running", "updated_at": now, **fields},
            "$push": {"stage_events": {"stage": stage, "at": now}},
        },
    )


def execute_alpaca_import(job_id: str, request: dict[str, Any]) -> None:
    from scripts.data_sources.alpaca_client import AlpacaAPIError
    from scripts.data_sources.alpaca_pipeline import download_alpaca_dataset, download_alpaca_raw_dataset

    collection = _import_collection()
    try:
        data_types = request["data_types"]
        combined = data_types == ["combined"] or {"trades", "quotes"}.issubset(data_types)
        include_bars = "bars" in data_types
        on_stage = lambda stage: _set_import_stage(job_id, stage)
        if combined:
            metadata = download_alpaca_dataset(
                symbol=request["symbol"],
                start=request["start_date"],
                end=request["end_date"],
                feed=request["feed"],
                output_dir=DATA_DIR,
                max_quote_age_ms=request["max_quote_age_ms"],
                include_bars=include_bars,
                bar_timeframe=request["timeframe"],
                overwrite=request["overwrite"],
                on_stage=on_stage,
            )
        else:
            metadata = download_alpaca_raw_dataset(
                symbol=request["symbol"],
                start=request["start_date"],
                end=request["end_date"],
                feed=request["feed"],
                data_types=data_types,
                output_dir=DATA_DIR,
                bar_timeframe=request["timeframe"],
                overwrite=request["overwrite"],
                on_stage=on_stage,
            )
        now = now_utc()
        collection.update_one(
            {"job_id": job_id},
            {"$set": {"status": "completed", "stage": "COMPLETED", "metadata": metadata, "updated_at": now, "completed_at": now},
             "$push": {"stage_events": {"stage": "COMPLETED", "at": now}}},
        )
    except Exception as exc:
        now = now_utc()
        if isinstance(exc, (AlpacaAPIError, ValueError, FileExistsError)):
            message = str(exc)[:400]
        else:
            logger.exception("Alpaca import job %s failed", job_id)
            message = "We couldn't prepare this dataset. Check the selected date range and data options, then try again."
        collection.update_one(
            {"job_id": job_id},
            {"$set": {"status": "failed", "stage": "FAILED", "error": message, "updated_at": now, "completed_at": now},
             "$push": {"stage_events": {"stage": "FAILED", "at": now}}},
        )


def execute_graph(job_id: str, request: dict[str, Any]) -> None:
    collection = jobs_collection()
    logger.info("Backtest job %s started", job_id)
    collection.update_one(
        {"job_id": job_id},
        {"$set": {"status": "running", "updated_at": now_utc()}},
    )
    try:
        result = {}
        previous_log_count = 0
        for current in graph.stream(request, stream_mode="values"):
            result = current
            logs = current.get("iteration_log", [])
            for message in logs[previous_log_count:]:
                match = re.match(r"^\[([^\]]+)\]\s*(.*)$", message)
                if not match:
                    continue
                stage, summary = match.groups()
                now = now_utc()
                collection.update_one(
                    {"job_id": job_id},
                    {"$set": {"current_stage": stage, "updated_at": now},
                     "$push": {"stage_events": {"stage": stage, "at": now, "message": summary[:240]}}},
                )
            previous_log_count = len(logs)
        outcome = result.get("outcome")
        serialized = dict(result)
        if outcome is not None and hasattr(outcome, "model_dump"):
            serialized["outcome"] = outcome.model_dump()
        hypothesis = result.get("hypothesis")
        if hypothesis is not None and hasattr(hypothesis, "model_dump"):
            serialized["hypothesis"] = hypothesis.model_dump()

        if result.get("workflow_error"):
            if getattr(outcome, "status", None) == "success" and getattr(outcome, "metrics", None) is not None:
                # Preserve a valid completed backtest if a later refinement or
                # persistence step fails. Do not label returned metrics as a
                # failed execution.
                job_status = "completed"
                serialized["refinement_status"] = "stopped"
                if result.get("failure_stage") == "persistence":
                    serialized["refinement_message"] = (
                        "The backtest passed evaluation, but we couldn't save the approved strategy to your account. "
                        "The completed metrics are available below."
                    )
                else:
                    serialized["refinement_message"] = (
                        "The latest backtest completed, but we couldn't generate the next strategy. "
                        "Check AI provider availability and try again; the latest metrics are below."
                    )
                public_error = None
            else:
                job_status = "failed"
                public_error = {
                    "code": str(result.get("failure_stage", "workflow_error"))[:64],
                    "message": "We couldn't complete this strategy run. Try adjusting the strategy description or dataset.",
                }
        elif getattr(outcome, "status", None) == "timeout":
            job_status = "timed_out"
            public_error = None
        else:
            job_status = "completed"
            public_error = None

        # Do not expose prompts, generated source, stack traces or compiler output
        # through the job polling endpoint. The authenticated owner receives only
        # the outcome and compact evaluation summary.
        serialized.pop("workflow_error", None)
        serialized.pop("failure_stage", None)
        serialized.pop("user_prompt", None)
        serialized.pop("strategy_source", None)
        serialized["max_iterations"] = request.get("max_iterations", settings.max_iterations)
        if isinstance(serialized.get("outcome"), dict):
            serialized["outcome"].pop("stderr", None)
            serialized["outcome"].pop("stdout", None)
        logger.info("Backtest job %s completed with status %s", job_id, job_status)

        finished_at = now_utc()
        terminal_stage = "execution_completed" if job_status == "completed" else job_status

        collection.update_one(
            {"job_id": job_id},
            {"$set": {
                "status": job_status,
                "current_stage": terminal_stage,
                "result": serialized,
                "error": public_error,
                "updated_at": finished_at,
                "completed_at": finished_at,
            }, "$push": {"stage_events": {"stage": terminal_stage, "at": finished_at}}},
        )
    except Exception:
        logger.exception("Backtest job %s failed", job_id)
        failed_at = now_utc()
        collection.update_one(
            {"job_id": job_id},
            {"$set": {
                "status": "failed",
                "current_stage": "failed",
                "error": {"code": "execution_failed", "message": "Backtest execution failed"},
                "updated_at": failed_at,
                "completed_at": failed_at,
            }, "$push": {"stage_events": {"stage": "failed", "at": failed_at}}},
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Jobs interrupted by a process restart are visible as failures instead of
    # remaining in a false running state forever. Queued jobs are still pending.
    try:
        jobs_collection().update_many(
            {"status": "running"},
            {"$set": {
                "status": "failed",
                "error": {"code": "orchestrator_restart", "message": "Orchestrator restarted during execution"},
                "updated_at": now_utc(),
            }},
        )
    except Exception:
        logger.exception("Could not reconcile interrupted jobs during startup")
    yield
    mongo_client.close()


app = FastAPI(title="HyperTick Orchestrator API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.post("/api/auth/signup", status_code=status.HTTP_201_CREATED)
async def signup(request: SignupRequest):
    users = auth_database().users
    users.create_index("email", unique=True)
    user = {
        "_id": str(uuid.uuid4()),
        "name": request.name,
        "email": request.email,
        "password_hash": _password_hash(request.password),
        "created_at": now_utc(),
    }
    try:
        users.insert_one(user)
    except DuplicateKeyError as exc:
        raise HTTPException(status_code=409, detail={"message": "An account with this email already exists."}) from exc
    return {"access_token": _create_jwt(user), "token_type": "bearer", "user": _public_user(user)}


@app.post("/api/auth/login")
async def login(request: LoginRequest):
    user = auth_database().users.find_one({"email": request.email})
    if not user or not _password_matches(request.password, user.get("password_hash", "")):
        raise HTTPException(status_code=401, detail={"message": "Email or password is incorrect."})
    return {"access_token": _create_jwt(user), "token_type": "bearer", "user": _public_user(user)}


@app.get("/api/auth/me")
async def current_account(user_id: str = Depends(authenticated_user)):
    user = auth_database().users.find_one({"_id": user_id})
    if not user:
        raise HTTPException(status_code=401, detail={"message": "Please sign in again."})
    return _public_user(user)


@app.get("/api/datasets")
async def get_datasets(user_id: str = Depends(authenticated_user)):
    return {"datasets": [_public_dataset(item) for item in registered_datasets() if _dataset_is_visible(item, user_id)]}


@app.post("/api/datasets/upload", status_code=status.HTTP_201_CREATED)
async def upload_dataset(
    file: UploadFile = File(...),
    symbol: str = Form(..., min_length=1, max_length=20),
    timestamp_unit: Literal["s", "ms", "us", "ns"] = Form(...),
    user_id: str = Depends(authenticated_user),
):
    """Validate and register an uploaded CSV, Parquet, or Arrow tick dataset."""
    from scripts.ingest_ticks import _normalize_columns, load_source, register_index, write_arrow

    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,19}", symbol):
        raise HTTPException(status_code=422, detail={"message": "Enter a valid ticker symbol."})
    filename = Path(file.filename or "").name
    suffix = Path(filename).suffix.lower()
    if suffix not in {".csv", ".parquet", ".pq", ".arrow"}:
        raise HTTPException(status_code=415, detail={"message": "Upload a CSV, Parquet, or Arrow file."})

    max_upload_bytes = 50 * 1024 * 1024
    upload_id = uuid.uuid4().hex
    temp_path = DATA_DIR / f".upload-{upload_id}{suffix}"
    dataset_id = f"upload_{symbol.lower()}_{upload_id[:16]}"
    output_path = DATA_DIR / f"{dataset_id}.arrow"
    size = 0
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with temp_path.open("wb") as destination:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > max_upload_bytes:
                    raise HTTPException(status_code=413, detail={"message": "Dataset uploads are limited to 50 MB."})
                destination.write(chunk)
        if size == 0:
            raise HTTPException(status_code=422, detail={"message": "Choose a non-empty dataset file."})

        table = _normalize_columns(load_source(temp_path), timestamp_unit)
        write_arrow(table, output_path)
        metadata = {
            "dataset_id": dataset_id,
            "symbol": symbol,
            "source": "user_upload",
            "owner_id": user_id,
            "data_provider": "local_file",
            "feed": None,
            "synthetic": False,
            "is_synthetic": False,
            "record_count": len(table),
            "rows": len(table),
            "start_ts": int(table.column("timestamp_ns")[0].as_py()),
            "end_ts": int(table.column("timestamp_ns")[-1].as_py()),
            "timestamp_unit": "ns",
            "schema_version": 1,
            "created_at": now_utc().isoformat(),
            "output_path": output_path.name,
            "backtest_compatible": True,
            "validation": {
                "passed": True,
                "required_columns": ["timestamp_ns", "bid", "ask", "last", "volume"],
                "checks": ["required columns", "valid prices and volume", "ordered unique timestamps"],
            },
        }
        register_index(DATA_DIR / "index.json", dataset_id, metadata)
        return {"dataset": _public_dataset(metadata), "validation": metadata["validation"]}
    except HTTPException:
        output_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        output_path.unlink(missing_ok=True)
        logger.info("Rejected uploaded dataset (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=422,
            detail={"message": "Dataset validation failed. Check the required columns, timestamp unit, and row values."},
        ) from exc
    finally:
        temp_path.unlink(missing_ok=True)
        await file.close()


@app.get("/api/data-sources/alpaca/status")
async def alpaca_status(user_id: str = Depends(authenticated_user)):
    from scripts.data_sources.alpaca_client import AlpacaAPIError, AlpacaClient

    key_configured = bool(os.getenv("APCA_API_KEY_ID") and os.getenv("APCA_API_SECRET_KEY"))
    feed = os.getenv("ALPACA_DATA_FEED", "iex")
    if not key_configured:
        return {"credentials_configured": False, "connection_verified": False,
                "status": "not_configured", "feed": feed, "message": "Set Alpaca API credentials in the backend environment."}
    try:
        AlpacaClient(feed=feed, max_retries=0, timeout_seconds=8).verify_access()
        return {"credentials_configured": True, "connection_verified": True,
                "status": "verified", "feed": feed, "message": "Authenticated access to Alpaca market data is verified."}
    except AlpacaAPIError as exc:
        message = str(exc)
        if "HTTP 401" in message:
            state = "authentication_failed"
        elif "HTTP 403" in message:
            state = "permission_denied"
        else:
            state = "temporarily_unavailable"
        return {"credentials_configured": True, "connection_verified": False,
                "status": state, "feed": feed, "message": message}
    except Exception:
        return {"credentials_configured": True, "connection_verified": False,
                "status": "temporarily_unavailable", "feed": feed,
                "message": "Could not verify Alpaca access. Check the backend service and try again."}


@app.post("/api/datasets/import/alpaca", status_code=status.HTTP_202_ACCEPTED)
async def submit_alpaca_import(
    request: AlpacaImportRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
    user_id: str = Depends(authenticated_user),
):
    try:
        request_bytes = int(http_request.headers.get("content-length", "0"))
    except ValueError:
        request_bytes = settings.max_request_body_bytes + 1
    enforce_submission_limits(user_id, request_bytes)
    if not (os.getenv("APCA_API_KEY_ID") and os.getenv("APCA_API_SECRET_KEY")):
        raise HTTPException(status_code=503, detail={"code": "alpaca_not_configured", "message": "Alpaca credentials are not configured on the backend."})
    job_id = str(uuid.uuid4())
    now = now_utc()
    _import_collection().insert_one({
        "job_id": job_id,
        "owner_id": user_id,
        "status": "queued",
        "current_stage": "queued",
        "stage": "QUEUED",
        "request": request.model_dump(),
        "stage_events": [{"stage": "QUEUED", "at": now}],
        "metadata": None,
        "error": None,
        "created_at": now,
        "updated_at": now,
        "completed_at": None,
    })
    background_tasks.add_task(execute_alpaca_import, job_id, request.model_dump())
    return {"job_id": job_id, "status": "queued", "stage": "QUEUED"}


@app.get("/api/datasets/import/{job_id}")
async def get_alpaca_import(job_id: str, user_id: str = Depends(authenticated_user)):
    try:
        uuid.UUID(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "invalid_job_id", "message": "Invalid import job ID"}) from exc
    job = _import_collection().find_one({"job_id": job_id, "owner_id": user_id}, {"_id": 0, "owner_id": 0})
    if job is None:
        raise HTTPException(status_code=404, detail={"code": "import_job_not_found", "message": "Dataset import job not found"})
    return job


@app.get("/api/datasets/library")
async def get_dataset_library(user_id: str = Depends(authenticated_user)):
    return {"datasets": [_public_dataset(item) for item in dataset_library() if _dataset_is_visible(item, user_id)]}


def _dataset_metadata(dataset_id: str, user_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", dataset_id):
        raise HTTPException(status_code=400, detail={"code": "invalid_dataset_id", "message": "Invalid dataset ID"})
    item = next((dataset for dataset in dataset_library() if dataset["dataset_id"] == dataset_id), None)
    if item is None or not _dataset_is_visible(item, user_id):
        raise HTTPException(status_code=404, detail={"code": "dataset_not_found", "message": "Dataset not found"})
    return _public_dataset(item)


def _dataset_files(item: dict[str, Any]) -> list[Path]:
    files = []
    for relative in [item.get("output_path"), *(item.get("raw_paths") or {}).values()]:
        if not relative:
            continue
        candidate = (DATA_DIR / str(relative)).resolve()
        if candidate.is_relative_to(DATA_DIR) and candidate.is_file():
            files.append(candidate)
    return files


@app.get("/api/datasets/{dataset_id}")
async def get_dataset_details(dataset_id: str, user_id: str = Depends(authenticated_user)):
    item = _dataset_metadata(dataset_id, user_id)
    files = _dataset_files(item)
    return {
        **item,
        "file_size_bytes": sum(path.stat().st_size for path in files),
        "timestamp_range": {"start_ns": item.get("start_ts"), "end_ns": item.get("end_ts")},
        "validation_status": item.get("status", "validated" if item.get("backtest_compatible") else "raw_only"),
        "files_present": bool(files),
    }


@app.get("/api/datasets/{dataset_id}/preview")
async def get_dataset_preview(dataset_id: str, user_id: str = Depends(authenticated_user)):
    item = _dataset_metadata(dataset_id, user_id)
    output = item.get("output_path")
    rows = []
    columns: list[str] = []
    if output:
        path = (DATA_DIR / str(output)).resolve()
        if not path.is_relative_to(DATA_DIR) or not path.is_file():
            raise HTTPException(status_code=404, detail={"code": "dataset_file_missing", "message": "Dataset file is unavailable"})
        try:
            import pyarrow.ipc as ipc
            with path.open("rb") as stream:
                reader = ipc.open_file(stream)
                batch = reader.get_batch(0).slice(0, 20)
                columns = batch.schema.names
                rows = batch.to_pylist()
                del batch
                del reader
        except Exception as exc:
            logger.exception("Could not preview Arrow dataset %s", dataset_id)
            raise HTTPException(status_code=422, detail={"code": "dataset_preview_failed", "message": "Could not read dataset preview"}) from exc
    else:
        for relative in (item.get("raw_paths") or {}).values():
            path = (DATA_DIR / str(relative)).resolve()
            if not path.is_relative_to(DATA_DIR) or not path.is_file():
                continue
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    if len(rows) >= 20:
                        break
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            if rows:
                break
        if rows:
            columns = sorted({key for row in rows for key in row})
    return {"dataset_id": dataset_id, "columns": columns, "rows": rows, "row_limit": 20}


@app.post("/api/backtests", status_code=status.HTTP_202_ACCEPTED)
async def submit_backtest(
    request: RunRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
    user_id: str = Depends(authenticated_user),
):
    require_registered_dataset(request.dataset_id, user_id)
    try:
        request_bytes = int(http_request.headers.get("content-length", "0"))
    except ValueError:
        request_bytes = settings.max_request_body_bytes + 1
    enforce_submission_limits(user_id, request_bytes)
    job_id = str(uuid.uuid4())
    maximum = min(request.max_iterations if request.max_iterations is not None else settings.max_iterations, 3)
    collection = jobs_collection()
    created = now_utc()
    collection.insert_one({
        "job_id": job_id,
        "owner_id": user_id,
        "status": "queued",
        "current_stage": "queued",
        "stage_events": [{"stage": "queued", "at": created}],
        "request": request.model_dump(),
        "result": None,
        "error": None,
        "created_at": created,
        "updated_at": created,
        "completed_at": None,
    })
    graph_request = {
        "task_id": job_id,
        "user_prompt": request.prompt,
        "dataset_id": request.dataset_id,
        "max_iterations": maximum,
    }
    background_tasks.add_task(execute_graph, job_id, graph_request)
    return {"job_id": job_id, "status": "queued"}


@app.get("/api/backtests/{job_id}")
async def get_backtest(job_id: str, user_id: str = Depends(authenticated_user)):
    try:
        uuid.UUID(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "invalid_job_id", "message": "Invalid job ID"}) from exc
    job = jobs_collection().find_one({"job_id": job_id, "owner_id": user_id}, {"_id": 0})
    if job is None:
        raise HTTPException(status_code=404, detail={"code": "job_not_found", "message": "Backtest job not found"})
    return job


@app.post("/api/run", response_model=RunResponse)
async def run_backtest_legacy(
    request: RunRequest,
    http_request: Request,
    user_id: str = Depends(authenticated_user),
):
    """Synchronous legacy API retained for callers that depend on the old response."""
    require_registered_dataset(request.dataset_id, user_id)
    try:
        request_bytes = int(http_request.headers.get("content-length", "0"))
    except ValueError:
        request_bytes = settings.max_request_body_bytes + 1
    enforce_submission_limits(user_id, request_bytes)
    maximum = min(request.max_iterations if request.max_iterations is not None else settings.max_iterations, 3)
    try:
        result = graph.invoke({
            "user_prompt": request.prompt,
            "dataset_id": request.dataset_id,
            "max_iterations": maximum,
        })
    except Exception:
        logger.exception("Legacy backtest execution failed")
        raise HTTPException(
            status_code=503,
            detail={"code": "execution_failed", "message": "Backtest execution failed"},
        )

    hypothesis = result.get("hypothesis")
    outcome = result.get("outcome")
    outcome_text = f"Status: {getattr(outcome, 'status', 'failed')}"
    if getattr(outcome, "metrics", None):
        metrics = outcome.metrics
        outcome_text += (
            f" (Sharpe: {metrics.sharpe_ratio:.2f}, Drawdown: {metrics.max_drawdown_pct:.1f}%, "
            f"Return: {metrics.total_return_pct:.1f}%)"
        )
    return RunResponse(
        task_id=result.get("task_id", ""),
        iteration=result.get("iteration", 0),
        max_iterations=maximum,
        user_prompt=request.prompt,
        dataset_id=request.dataset_id,
        hypothesis=hypothesis.name if hasattr(hypothesis, "name") else str(hypothesis or ""),
        strategy_source=result.get("strategy_source", ""),
        outcome=outcome_text,
        reflection_notes=result.get("reflection_notes", ""),
        iteration_log=result.get("iteration_log", []),
        approved=bool(result.get("approved", False)),
    )
@app.get("/api/health")
async def health_check():
    return {"status": "ok", "llm_provider": settings.llm_provider}


@app.get("/api/ready")
async def readiness_check(response: Response):
    components = {
        "api": "available",
        "mongodb": "unavailable",
        "redis": "unavailable",
        "rabbitmq": "unavailable",
        "consumer": "unavailable",
        "worker": "unavailable",
    }
    try:
        mongo_client.admin.command("ping")
        components["mongodb"] = "available"
    except Exception:
        pass
    try:
        redis_client = redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1)
        try:
            redis_client.ping()
            components["redis"] = "available"
        finally:
            redis_client.close()
    except Exception:
        pass
    try:
        connection = pika.BlockingConnection(pika.URLParameters(settings.rabbitmq_url))
        components["rabbitmq"] = "available"
        try:
            channel = connection.channel()
            queue_state = channel.queue_declare(queue="backtest_tasks", passive=True)
            consumer_count = queue_state.method.consumer_count
            components["consumer"] = "available" if consumer_count > 0 else "unavailable"
            # A consumer only subscribes after verifying its Docker Engine and
            # the configured worker image during startup.
            components["worker"] = "available" if consumer_count > 0 else "unavailable"
        except Exception:
            components["consumer"] = "unavailable"
            components["worker"] = "unavailable"
        finally:
            connection.close()
    except Exception:
        pass
    if any(components[name] != "available" for name in ("mongodb", "redis", "rabbitmq", "consumer", "worker")):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not_ready", "components": components}
    return {"status": "ready", "components": components}


@app.middleware("http")
async def request_size_limit(request: Request, call_next):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > settings.max_request_body_bytes:
                from fastapi.responses import JSONResponse
                return JSONResponse(
                    status_code=413,
                    content={"detail": {"code": "request_too_large", "message": "Request body is too large"}},
                )
        except ValueError:
            from fastapi.responses import JSONResponse
            return JSONResponse(
                status_code=400,
                content={"detail": {"code": "invalid_content_length", "message": "Invalid request size"}},
            )
    return await call_next(request)

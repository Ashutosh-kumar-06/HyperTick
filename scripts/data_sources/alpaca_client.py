"""Small, credential-safe client for Alpaca's historical stock data API."""

from __future__ import annotations

import json
import os
import random
import email.utils
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time as datetime_time, timezone
from pathlib import Path
from typing import Any, Iterator

API_ROOT = "https://data.alpaca.markets/v2/stocks"
DEFAULT_FEED = "iex"
VALID_FEEDS = {"iex", "sip", "boats", "otc"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Alpaca API keys must never follow an HTTP redirect to another endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AlpacaAPIError(RuntimeError):
    """Safe-to-display provider error. Never includes credentials or request headers."""


def load_root_env() -> None:
    """Load the project root .env without overriding explicitly exported variables."""
    try:
        from dotenv import load_dotenv
    except ImportError as exc:
        raise AlpacaAPIError("Install project ingestion dependencies, including python-dotenv") from exc
    project_root = Path(__file__).resolve().parents[2]
    load_dotenv(project_root / ".env", override=False)


def parse_utc_bound(value: str, *, end_of_date: bool = False) -> datetime:
    """Parse YYYY-MM-DD or RFC3339 and return an aware UTC datetime."""
    try:
        parsed_date = date.fromisoformat(value)
    except ValueError:
        parsed_date = None
    if parsed_date is not None:
        if end_of_date:
            return datetime.combine(parsed_date, datetime_time.max, tzinfo=timezone.utc)
        return datetime.combine(parsed_date, datetime_time.min, tzinfo=timezone.utc)
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        result = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"Invalid date/time {value!r}; use YYYY-MM-DD or RFC3339") from exc
    if result.tzinfo is None:
        raise ValueError("Date/time values must include a timezone")
    return result.astimezone(timezone.utc)


def alpaca_timestamp(value: str) -> int:
    """Convert RFC3339 timestamp to exact Unix nanoseconds without float rounding."""
    import re

    match = re.fullmatch(
        r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)",
        value,
    )
    if not match:
        raise ValueError(f"Invalid RFC3339 timestamp {value!r}")
    whole, fraction, zone = match.groups()
    offset = "+00:00" if zone == "Z" else zone
    instant = datetime.fromisoformat(whole + offset).astimezone(timezone.utc)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    delta = instant - epoch
    seconds = delta.days * 86_400 + delta.seconds
    timestamp_ns = seconds * 1_000_000_000 + int((fraction or "").ljust(9, "0") or "0")
    if not -(2**63) <= timestamp_ns <= 2**63 - 1:
        raise ValueError("Alpaca timestamp is outside the signed int64 nanosecond range")
    return timestamp_ns


class AlpacaClient:
    def __init__(
        self,
        key_id: str | None = None,
        secret_key: str | None = None,
        feed: str | None = None,
        *,
        timeout_seconds: float = 30.0,
        max_retries: int = 5,
        page_limit: int = 10_000,
        sleep=time.sleep,
        random_uniform=random.uniform,
    ):
        load_root_env()
        self.key_id = key_id or os.getenv("APCA_API_KEY_ID", "")
        self.secret_key = secret_key or os.getenv("APCA_API_SECRET_KEY", "")
        if not self.key_id or not self.secret_key:
            raise AlpacaAPIError(
                "Alpaca credentials are missing. Set APCA_API_KEY_ID and APCA_API_SECRET_KEY in the environment or root .env."
            )
        self.feed = feed or os.getenv("ALPACA_DATA_FEED", DEFAULT_FEED)
        if self.feed not in VALID_FEEDS:
            raise ValueError(f"Unsupported Alpaca feed {self.feed!r}; choose {', '.join(sorted(VALID_FEEDS))}")
        if not 1 <= page_limit <= 10_000:
            raise ValueError("page_limit must be between 1 and 10000")
        if max_retries < 0:
            raise ValueError("max_retries cannot be negative")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.page_limit = page_limit
        self._sleep = sleep
        self._random_uniform = random_uniform
        self._opener = urllib.request.build_opener(_NoRedirect())

    def _request_page(self, endpoint: str, params: dict[str, str]) -> dict[str, Any]:
        url = f"{API_ROOT}/{endpoint}?{urllib.parse.urlencode(params)}"
        headers = {
            "APCA-API-KEY-ID": self.key_id,
            "APCA-API-SECRET-KEY": self.secret_key,
            "Accept": "application/json",
        }
        for attempt in range(self.max_retries + 1):
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with self._opener.open(request, timeout=self.timeout_seconds) as response:
                    try:
                        payload = json.loads(response.read())
                    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                        raise AlpacaAPIError("Alpaca returned invalid JSON") from exc
                    if not isinstance(payload, dict):
                        raise AlpacaAPIError("Alpaca returned an unexpected response format")
                    return payload
            except urllib.error.HTTPError as exc:
                if exc.code == 401:
                    raise AlpacaAPIError("Alpaca rejected the API credentials (HTTP 401)") from None
                if exc.code == 403:
                    raise AlpacaAPIError("Alpaca denied this data request; check feed permissions (HTTP 403)") from None
                if exc.code != 429 and not 500 <= exc.code <= 599:
                    raise AlpacaAPIError(f"Alpaca rejected the request (HTTP {exc.code})") from None
                if attempt >= self.max_retries:
                    if exc.code == 429:
                        raise AlpacaAPIError("Alpaca rate limit persisted after bounded retries (HTTP 429)") from None
                    raise AlpacaAPIError(f"Alpaca service remained unavailable after bounded retries (HTTP {exc.code})") from None
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                self._sleep(self._retry_delay(attempt, retry_after))
            except (TimeoutError, urllib.error.URLError, OSError) as exc:
                if attempt >= self.max_retries:
                    reason = getattr(exc, "reason", None)
                    if isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError):
                        raise AlpacaAPIError("Timed out contacting Alpaca after bounded retries") from None
                    raise AlpacaAPIError("Network error contacting Alpaca after bounded retries") from None
                self._sleep(self._retry_delay(attempt, None))
        raise AlpacaAPIError("Alpaca request failed")

    def _retry_delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                delay = max(0.0, float(retry_after))
                if delay > 300.0:
                    raise AlpacaAPIError("Alpaca requested a retry delay beyond the configured five-minute safety bound")
                return delay
            except ValueError:
                try:
                    retry_at = email.utils.parsedate_to_datetime(retry_after)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    delay = max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
                    if delay > 300.0:
                        raise AlpacaAPIError("Alpaca requested a retry delay beyond the configured five-minute safety bound")
                    return delay
                except AlpacaAPIError:
                    raise
                except (TypeError, ValueError, OverflowError):
                    pass
        return min(30.0, 0.5 * (2**attempt)) + self._random_uniform(0.0, 0.25)

    def iter_records(
        self,
        kind: str,
        symbol: str,
        start: str,
        end: str,
        *,
        timeframe: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        if kind not in {"trades", "quotes", "bars"}:
            raise ValueError("kind must be trades, quotes, or bars")
        clean_symbol = symbol.strip().upper()
        if not clean_symbol or "," in clean_symbol:
            raise ValueError("Provide exactly one non-empty stock symbol per download")
        start_dt = parse_utc_bound(start)
        end_dt = parse_utc_bound(end, end_of_date=True)
        if start_dt > end_dt:
            raise ValueError("Start date/time must be earlier than end date/time")
        if kind == "bars" and not timeframe:
            raise ValueError("A timeframe is required when downloading bars")

        # Preserve caller-supplied RFC3339 precision/time zone. Alpaca accepts
        # date-only bounds directly and treats the end date as inclusive.
        params = {
            "symbols": clean_symbol,
            "start": start,
            "end": end,
            "feed": self.feed,
            "limit": str(self.page_limit),
            "sort": "asc",
        }
        if kind == "bars":
            params["timeframe"] = str(timeframe)
        result_key = kind
        endpoint = kind
        page_token: str | None = None
        seen_tokens: set[str] = set()
        previous_timestamp: int | None = None
        while True:
            page_params = dict(params)
            if page_token:
                page_params["page_token"] = page_token
            payload = self._request_page(endpoint, page_params)
            records_by_symbol = payload.get(result_key)
            if not isinstance(records_by_symbol, dict):
                raise AlpacaAPIError(f"Alpaca response did not contain a {result_key} object")
            records = records_by_symbol.get(clean_symbol, [])
            if not isinstance(records, list):
                raise AlpacaAPIError(f"Alpaca returned malformed {result_key} records")
            for record in records:
                if not isinstance(record, dict):
                    raise AlpacaAPIError(f"Alpaca returned a malformed {kind[:-1]} record")
                timestamp = record.get("t")
                if not isinstance(timestamp, str):
                    raise AlpacaAPIError(f"Alpaca {kind[:-1]} record is missing timestamp")
                timestamp_ns = alpaca_timestamp(timestamp)
                if previous_timestamp is not None and timestamp_ns < previous_timestamp:
                    raise AlpacaAPIError(f"Alpaca {kind} pages were not in ascending chronological order")
                previous_timestamp = timestamp_ns
                yield record
            token = payload.get("next_page_token")
            if not token:
                break
            token = str(token)
            if token in seen_tokens:
                raise AlpacaAPIError("Alpaca repeated a pagination token; stopping to prevent an infinite loop")
            seen_tokens.add(token)
            page_token = token

    def iter_trades(self, symbol: str, start: str, end: str):
        return self.iter_records("trades", symbol, start, end)

    def iter_quotes(self, symbol: str, start: str, end: str):
        return self.iter_records("quotes", symbol, start, end)

    def iter_bars(self, symbol: str, start: str, end: str, timeframe: str = "1Min"):
        return self.iter_records("bars", symbol, start, end, timeframe=timeframe)

    def verify_access(self, symbol: str = "SPY") -> None:
        """Make a backend-only authenticated request without exposing key material."""
        clean_symbol = symbol.strip().upper()
        if not clean_symbol or "," in clean_symbol:
            raise ValueError("Provide exactly one non-empty stock symbol")
        self._request_page(
            f"{clean_symbol}/trades/latest",
            {"feed": self.feed},
        )


def iso_day(value: str, *, end: bool = False) -> str:
    parsed = parse_utc_bound(value, end_of_date=end)
    return parsed.date().isoformat()

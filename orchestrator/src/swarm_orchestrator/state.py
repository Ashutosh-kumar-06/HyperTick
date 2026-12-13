import math
import re

from pydantic import BaseModel, Field, field_validator
from typing import Annotated, Literal, Optional, TypedDict
import operator


class StrategyHypothesis(BaseModel):
    name: str
    description: str
    parameters: dict[str, str | float | int] = Field(default_factory=dict)
    symbols: list[str] = Field(default_factory=lambda: ["SPY"])
    assumptions: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    fully_specified: bool = False

    @field_validator("name", "description")
    @classmethod
    def non_empty_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator("symbols")
    @classmethod
    def valid_symbols(cls, value: list[str]) -> list[str]:
        if not value or any(not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,19}", symbol.strip().upper()) for symbol in value):
            raise ValueError("symbols must be non-empty ticker identifiers")
        return list(dict.fromkeys(symbol.strip().upper() for symbol in value))

    @field_validator("parameters")
    @classmethod
    def finite_parameters(cls, value):
        for key, parameter in value.items():
            if not key.strip():
                raise ValueError("parameter names must not be empty")
            if isinstance(parameter, float) and not math.isfinite(parameter):
                raise ValueError(f"parameter {key} must be finite")
        return value


class BacktestMetrics(BaseModel):
    sharpe_ratio: float = 0.0
    max_drawdown_pct: float = 0.0
    total_return_pct: float = 0.0
    ticks_processed: int = 0
    completed_trades: int = 0
    avg_latency_us: float = 0.0
    p50_latency_us: float = 0.0
    p95_latency_us: float = 0.0
    p99_latency_us: float = 0.0
    elapsed_ms: float = 0.0
    ticks_per_second: float = 0.0
    annualized_return_pct: Optional[float] = None
    profit_factor: Optional[float] = None
    win_rate_pct: Optional[float] = None
    average_trade_pnl: Optional[float] = None
    winning_trades: Optional[int] = None
    losing_trades: Optional[int] = None


class BacktestOutcome(BaseModel):
    task_id: str
    status: Literal["success", "compile_error", "runtime_error", "timeout", "segfault", "pending"]
    metrics: Optional[BacktestMetrics] = None
    analytics: dict = Field(default_factory=dict)
    stderr: str = ""
    stdout: str = ""


class SwarmState(TypedDict, total=False):
    """Immutable state schema for the LangGraph control loop (REQ-1.1–1.4)."""

    task_id: str
    iteration: int
    max_iterations: int
    user_prompt: str
    dataset_id: str
    hypothesis: StrategyHypothesis
    strategy_source: str
    outcome: BacktestOutcome
    reflection_notes: str
    iteration_log: Annotated[list[str], operator.add]
    approved: bool
    workflow_error: str
    failure_stage: str

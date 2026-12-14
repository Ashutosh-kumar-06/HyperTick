"""REQ-1.3 / REQ-1.4: Evaluator Node and reflection routing."""

from __future__ import annotations

import json
import time

import pika
from langchain_core.messages import HumanMessage, SystemMessage
from pymongo import MongoClient

from swarm_orchestrator.broker.crdt_state import SwarmStateCRDT
from swarm_orchestrator.broker.rabbitmq import (
    BacktestResultPayload,
    BacktestTaskPayload,
    declare_topology,
    declare_result_queue,
    new_result_queue,
    parse_result,
    publish_task,
)
from swarm_orchestrator.broker.redis_cache import AgentMemoryCache
from swarm_orchestrator.config import Settings
from swarm_orchestrator.llm_factory import create_llm
from swarm_orchestrator.llm_invocation import invoke_with_deadline
from swarm_orchestrator.prompts import EVALUATOR_SYSTEM
from swarm_orchestrator.state import BacktestMetrics, BacktestOutcome, SwarmState


def _wait_for_result(
    channel: pika.adapters.blocking_connection.BlockingChannel,
    queue: str,
    task_id: str,
    timeout: float,
) -> BacktestResultPayload | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        method, _, body = channel.basic_get(queue=queue, auto_ack=False)
        if method is None:
            time.sleep(0.25)
            continue
        try:
            result = parse_result(body)
        except Exception:
            channel.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
            continue
        if result.task_id != task_id:
            # A result on a private queue with the wrong ID is stale or corrupt.
            channel.basic_ack(delivery_tag=method.delivery_tag)
            continue
        channel.basic_ack(delivery_tag=method.delivery_tag)
        return result
    return None


def submit_and_evaluate_node(state: SwarmState, settings: Settings) -> dict:
    """Publish backtest task, wait for result, evaluate KPIs."""
    cache = AgentMemoryCache(settings.redis_url)

    params = pika.URLParameters(settings.rabbitmq_url)
    connection = pika.BlockingConnection(params)
    channel = connection.channel()
    declare_topology(channel)
    channel.confirm_delivery()
    result_queue = new_result_queue()
    declare_result_queue(channel, result_queue)

    hypothesis = state.get("hypothesis")
    task = BacktestTaskPayload(
        task_id=state.get("task_id", ""),
        iteration=state.get("iteration", 0),
        strategy_source=state.get("strategy_source", ""),
        dataset_id=state.get("dataset_id", "sample_spy_ticks"),
        reply_to=result_queue,
        metadata={
            "hypothesis": hypothesis.description if hypothesis else "",
            "symbols": hypothesis.symbols if hypothesis else [],
            "risk_free_rate_per_period": settings.risk_free_rate_per_period,
            "return_periods_per_year": settings.return_periods_per_year,
        },
    )
    publish_task(channel, task)

    task_id = state.get("task_id", "")
    try:
        raw = _wait_for_result(channel, result_queue, task_id, settings.backtest_timeout_sec)
    finally:
        # Leave the durable, expiring queue in place so late and duplicate
        # deliveries remain routable after a request timeout.
        connection.close()

    if raw is None:
        outcome = BacktestOutcome(task_id=task_id, status="timeout", stderr="Backtest result timeout")
    else:
        metrics = None
        analytics = {}
        if raw.metrics:
            required_metrics = {
                "sharpe_ratio", "max_drawdown_pct", "total_return_pct",
                "ticks_processed", "completed_trades", "avg_latency_us", "p99_latency_us", "elapsed_ms",
            }
            missing_metrics = required_metrics.difference(raw.metrics)
            if missing_metrics:
                return {
                    "outcome": BacktestOutcome(
                        task_id=raw.task_id,
                        status="runtime_error",
                        stderr=f"Worker result is missing metrics: {', '.join(sorted(missing_metrics))}",
                        stdout=raw.stdout,
                    ),
                    "approved": False,
                    "reflection_notes": "Worker returned incomplete execution metrics",
                    "workflow_error": "Incomplete execution result metrics",
                    "failure_stage": "evaluator",
                    "iteration_log": ["[evaluator] incomplete metrics payload"],
                }
            analytics = {
                key: raw.metrics[key]
                for key in ("equity_curve", "trade_pnl_histogram", "daily_returns")
                if key in raw.metrics
            }
            metrics = BacktestMetrics(**raw.metrics)
        if raw.status == "success" and metrics is None:
            return {
                "outcome": BacktestOutcome(
                    task_id=raw.task_id,
                    status="runtime_error",
                    stderr="Worker marked execution successful without metrics",
                    stdout=raw.stdout,
                ),
                "approved": False,
                "reflection_notes": "Execution result is incomplete",
                "workflow_error": "Successful worker result contains no metrics",
                "failure_stage": "evaluator",
                "iteration_log": ["[evaluator] successful result missing metrics"],
            }
        outcome = BacktestOutcome(
            task_id=raw.task_id,
            status=raw.status,  # type: ignore[arg-type]
            metrics=metrics,
            analytics=analytics,
            stderr=raw.stderr,
            stdout=raw.stdout,
        )

    approved = False
    reflection = ""

    if outcome.status != "success":
        reflection = f"Execution failed with status={outcome.status}. stderr: {outcome.stderr[:2000]}"
    elif outcome.metrics:
        m = outcome.metrics
        failures = []
        if m.max_drawdown_pct > settings.max_drawdown_pct:
            failures.append(f"Max drawdown {m.max_drawdown_pct:.2f}% exceeds {settings.max_drawdown_pct}%")
        if m.total_return_pct < settings.min_total_return_pct:
            failures.append(f"Total return {m.total_return_pct:.2f}% below {settings.min_total_return_pct}%")
        if m.avg_latency_us > settings.max_latency_us:
            failures.append(f"Avg latency {m.avg_latency_us:.2f}µs exceeds {settings.max_latency_us}µs")
        if m.sharpe_ratio < settings.min_sharpe_ratio:
            failures.append(f"Sharpe {m.sharpe_ratio:.2f} below minimum {settings.min_sharpe_ratio}")
        if m.completed_trades < settings.min_completed_trades:
            failures.append(
                f"Completed trades {m.completed_trades} below minimum {settings.min_completed_trades}"
            )

        if failures:
            reflection = "; ".join(failures)
        else:
            approved = True

    if not approved and not reflection:
        try:
            eval_input = json.dumps(outcome.model_dump(), indent=2)
            response = invoke_with_deadline(
                lambda: create_llm(settings),
                [
                    SystemMessage(content=EVALUATOR_SYSTEM),
                    HumanMessage(content=eval_input),
                ],
                settings.llm_request_timeout_sec,
            )
            raw_text = response.content if isinstance(response.content, str) else str(response.content)
            reflection = raw_text.strip()
        except Exception as exc:
            return {
                "outcome": outcome,
                "approved": False,
                "reflection_notes": f"Metric evaluation failed: {exc}",
                "workflow_error": f"Metric evaluation failed: {exc}",
                "failure_stage": "evaluator",
                "iteration_log": ["[evaluator] metric evaluation failed"],
            }

    cache.append_iteration(task_id, {
        "iteration": state.get("iteration", 0),
        "status": outcome.status,
        "notes": reflection or "approved",
        "metrics": outcome.metrics.model_dump() if outcome.metrics else None,
    })

    if settings.enable_crdt_sync:
        crdt = SwarmStateCRDT(settings.redis_url, settings.crdt_node_id or None)
        crdt.update_register(task_id, "reflection_notes", reflection)
        crdt.append_iteration(task_id, {
            "iteration": state.get("iteration", 0),
            "status": outcome.status,
            "notes": reflection or "approved",
            "metrics": outcome.metrics.model_dump() if outcome.metrics else None,
        })
        crdt.publish_for_sync(task_id)

    if approved:
        try:
            client = MongoClient(settings.mongodb_url)
            db = client.get_default_database()
            if db is None:
                raise RuntimeError("MongoDB URL must include a database name")
            hypothesis = state.get("hypothesis")
            db.strategies.replace_one({"task_id": task_id}, {
                "task_id": task_id,
                "hypothesis": hypothesis.model_dump() if hypothesis else None,
                "strategy_source": state.get("strategy_source", ""),
                "metrics": outcome.metrics.model_dump() if outcome.metrics else None,
            }, upsert=True)
            client.close()
        except Exception as exc:
            approved = False
            reflection = f"Strategy result persistence failed: {exc}"

    return {
        "outcome": outcome,
        "approved": approved,
        "reflection_notes": reflection,
        "workflow_error": reflection if reflection.startswith("Strategy result persistence failed:") else "",
        "failure_stage": "persistence" if reflection.startswith("Strategy result persistence failed:") else "",
        "iteration_log": [
            f"[evaluator] {'Strategy meets evaluation criteria' if approved else ('Backtest completed; strategy needs refinement. ' + reflection if outcome.status == 'success' else 'Backtest could not complete successfully') }"
        ],
    }


def should_reflect(state: SwarmState) -> str:
    """REQ-1.4: Reflection edge — route back to coder or end."""
    if state.get("workflow_error"):
        return "end"
    if state.get("approved"):
        return "end"
    if state.get("iteration", 0) >= state.get("max_iterations", 5):
        return "end"
    return "coder"

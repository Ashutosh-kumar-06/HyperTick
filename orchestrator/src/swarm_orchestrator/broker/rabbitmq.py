"""RabbitMQ task/result brokerage (REQ-2.1)."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pika
from pydantic import BaseModel, Field


EXCHANGE = "trading_swarm_exchange"
TASK_QUEUE = "backtest_tasks"
ROUTING_TASK = "backtest.task"
RESULT_QUEUE_PREFIX = "backtest_result_"


def new_result_queue() -> str:
    """Return an unguessable, per-attempt result queue name."""
    return f"{RESULT_QUEUE_PREFIX}{uuid.uuid4().hex}"


class BacktestTaskPayload(BaseModel):
    task_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    iteration: int = 0
    strategy_source: str
    strategy_filename: str = "strategy.cpp"
    dataset_id: str
    reply_to: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class BacktestResultPayload(BaseModel):
    task_id: str
    status: str
    metrics: dict[str, Any] | None = None
    stderr: str = ""
    stdout: str = ""
    exit_code: int = 0


def declare_topology(channel: pika.adapters.blocking_connection.BlockingChannel) -> None:
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="direct", durable=True)
    channel.queue_declare(queue=TASK_QUEUE, durable=True)
    channel.queue_bind(queue=TASK_QUEUE, exchange=EXCHANGE, routing_key=ROUTING_TASK)


def declare_result_queue(channel: pika.adapters.blocking_connection.BlockingChannel, queue: str) -> None:
    if not queue.startswith(RESULT_QUEUE_PREFIX) or len(queue) != len(RESULT_QUEUE_PREFIX) + 32:
        raise ValueError("Invalid result queue name")
    try:
        uuid.UUID(hex=queue[len(RESULT_QUEUE_PREFIX):])
    except ValueError as exc:
        raise ValueError("Invalid result queue name") from exc
    # Durable while a request is active; expires after an orchestrator crash.
    channel.queue_declare(queue=queue, durable=True, arguments={"x-expires": 86_400_000})


def publish_task(channel: pika.adapters.blocking_connection.BlockingChannel, payload: BacktestTaskPayload) -> None:
    declare_topology(channel)
    channel.basic_publish(
        exchange=EXCHANGE,
        routing_key=ROUTING_TASK,
        body=payload.model_dump_json(),
        properties=pika.BasicProperties(
            delivery_mode=2, content_type="application/json", correlation_id=payload.task_id,
            reply_to=payload.reply_to,
        ),
    )


def parse_result(body: bytes) -> BacktestResultPayload:
    return BacktestResultPayload.model_validate(json.loads(body))

"""RabbitMQ consumer — consumes backtest_tasks, spawns sandbox workers, publishes results."""

from __future__ import annotations

import json
import sys
import uuid

import pika
from pika.exceptions import UnroutableError

from swarm_consumer.config import ConsumerSettings
from swarm_consumer.sandbox import SandboxRunner, verify_worker_runtime

EXCHANGE = "trading_swarm_exchange"
TASK_QUEUE = "backtest_tasks"
ROUTING_TASK = "backtest.task"
RESULT_QUEUE_PREFIX = "backtest_result_"


def declare_topology(channel: pika.adapters.blocking_connection.BlockingChannel) -> None:
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="direct", durable=True)
    channel.queue_declare(queue=TASK_QUEUE, durable=True)
    channel.queue_bind(queue=TASK_QUEUE, exchange=EXCHANGE, routing_key=ROUTING_TASK)


def _validate_reply_queue(task_id: str, reply_to: str) -> None:
    if not reply_to.startswith(RESULT_QUEUE_PREFIX):
        raise ValueError("Invalid result queue")
    suffix = reply_to[len(RESULT_QUEUE_PREFIX):]
    if len(suffix) != 32:
        raise ValueError("Invalid result queue")
    try:
        uuid.UUID(hex=suffix)
    except ValueError as exc:
        raise ValueError("Invalid result queue") from exc


def handle_task(body: bytes, runner: SandboxRunner, channel: pika.adapters.blocking_connection.BlockingChannel) -> bool:
    payload = json.loads(body)
    task_id = payload["task_id"]
    reply_to = payload["reply_to"]
    _validate_reply_queue(task_id, reply_to)
    metadata = payload.get("metadata", {})

    def report_progress(stage: str) -> None:
        try:
            runner.report_job_stage(task_id, stage)
        except Exception:
            # Progress persistence must never prevent the isolated backtest from running.
            return

    try:
        result = runner.run_backtest(
            strategy_source=payload["strategy_source"],
            dataset_id=payload["dataset_id"],
            commission_bps=metadata.get("commission_bps", 1.0),
            slippage_bps=metadata.get("slippage_bps", 0.5),
            risk_free_rate_per_period=metadata.get("risk_free_rate_per_period", 0.0),
            return_periods_per_year=metadata.get("return_periods_per_year", 0.0),
            progress_callback=report_progress,
        )
    except Exception as exc:
        result = {
            "status": "runtime_error",
            "stderr": f"Sandbox execution failed: {exc}",
            "stdout": "",
            "exit_code": 1,
            "metrics": None,
        }

    response = {
        "task_id": task_id,
        "status": result["status"],
        "metrics": result.get("metrics"),
        "stderr": result.get("stderr", ""),
        "stdout": result.get("stdout", ""),
        "exit_code": result.get("exit_code", 0),
    }

    try:
        channel.basic_publish(
            exchange="",
            routing_key=reply_to,
            body=json.dumps(response),
            properties=pika.BasicProperties(
                delivery_mode=2,
                content_type="application/json",
                correlation_id=task_id,
            ),
            mandatory=True,
        )
    except UnroutableError:
        # The request's reply queue expired; do not retry the expensive task forever.
        return False
    return True


def main() -> None:
    settings = ConsumerSettings()
    runner = SandboxRunner(settings)
    instance = settings.consumer_instance_id or "consumer-local"
    verify_worker_runtime(runner.client, settings.worker_image)
    print(f"[{instance}] Docker Engine and worker image verified.", flush=True)

    params = pika.URLParameters(settings.rabbitmq_url)
    connection = pika.BlockingConnection(params)
    channel = connection.channel()
    declare_topology(channel)
    channel.confirm_delivery()
    channel.basic_qos(prefetch_count=settings.rabbitmq_prefetch)

    def callback(ch, method, properties, body):
        try:
            handle_task(body, runner, ch)
            ch.basic_ack(delivery_tag=method.delivery_tag)
        except Exception as exc:
            print(f"[{instance}] Task handler error: {exc}", file=sys.stderr)
            # Malformed tasks cannot recover; transient broker errors can.
            ch.basic_nack(
                delivery_tag=method.delivery_tag,
                requeue=not isinstance(exc, (ValueError, KeyError, TypeError)),
            )

    channel.basic_consume(queue=TASK_QUEUE, on_message_callback=callback)
    print(f"[{instance}] Consumer listening on backtest_tasks (prefetch={settings.rabbitmq_prefetch})...", flush=True)
    channel.start_consuming()


if __name__ == "__main__":
    main()

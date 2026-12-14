"""Run provider calls with a hard wall-clock deadline."""

from __future__ import annotations

import asyncio
import queue
import threading
from typing import Any


def invoke_with_deadline(model: Any, messages: list[Any], timeout_sec: float) -> Any:
    """Invoke a LangChain model asynchronously with a total time limit.

    A private daemon thread keeps this usable from both synchronous graph workers
    and async API routes. `asyncio.wait_for` cancels the provider's async request
    when the deadline expires.
    """
    if timeout_sec <= 0:
        raise ValueError("LLM request timeout must be greater than zero")

    result_queue: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def invoke() -> None:
        try:
            result = asyncio.run(asyncio.wait_for(model.ainvoke(messages), timeout=timeout_sec))
            result_queue.put((True, result))
        except asyncio.TimeoutError:
            result_queue.put((False, TimeoutError(f"LLM request exceeded the {timeout_sec:g}-second deadline")))
        except BaseException as exc:
            result_queue.put((False, exc))

    thread = threading.Thread(target=invoke, name="hypertick-llm-call", daemon=True)
    thread.start()
    thread.join(timeout_sec + 2.0)
    if thread.is_alive():
        raise TimeoutError(f"LLM request exceeded the {timeout_sec:g}-second deadline")

    succeeded, result = result_queue.get_nowait()
    if not succeeded:
        raise result
    return result

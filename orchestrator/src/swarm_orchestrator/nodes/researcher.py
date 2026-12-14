"""REQ-1.1: Researcher Node — generate strategy hypotheses."""

from __future__ import annotations

import json
import uuid

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError

from swarm_orchestrator.broker.crdt_state import SwarmStateCRDT
from swarm_orchestrator.config import Settings
from swarm_orchestrator.llm_factory import create_llm
from swarm_orchestrator.llm_invocation import invoke_with_deadline
from swarm_orchestrator.prompts import RESEARCHER_SYSTEM
from swarm_orchestrator.state import StrategyHypothesis, SwarmState


def _extract_text(content) -> str:
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and "text" in item:
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)


def researcher_node(state: SwarmState, settings: Settings) -> dict:
    task_id = state.get("task_id") or str(uuid.uuid4())
    prompt = state.get("user_prompt") or "Design a mean-reversion strategy for liquid US equities."

    llm = None
    iteration = state.get("iteration", 0)
    max_iterations = state.get("max_iterations", settings.max_iterations)
    feedback = state.get("reflection_notes", "")
    if iteration and feedback:
        prompt = (
            f"Original strategy request:\n{prompt}\n\n"
            f"Previous attempt: {iteration} of {max_iterations}. The backtest did not meet the evaluation criteria. "
            f"Revise the hypothesis using this feedback:\n{feedback}"
        )
    messages = [SystemMessage(content=RESEARCHER_SYSTEM), HumanMessage(content=prompt)]
    for attempt in range(2):
        try:
            if llm is None:
                llm = create_llm(settings)
            response = invoke_with_deadline(llm, messages, settings.llm_request_timeout_sec)
            raw_text = _extract_text(response.content)
            data = json.loads(raw_text)
            hypothesis = StrategyHypothesis.model_validate(data)
            break
        except (json.JSONDecodeError, ValidationError) as exc:
            if attempt == 1:
                return {
                    "task_id": task_id,
                    "workflow_error": f"Research hypothesis response did not match the required JSON schema ({type(exc).__name__})",
                    "failure_stage": "researcher",
                    "iteration_log": ["[researcher] hypothesis response invalid after one correction"],
                }
            if isinstance(exc, ValidationError):
                invalid_fields = sorted({".".join(str(part) for part in item["loc"]) for item in exc.errors()})
                detail = ", ".join(invalid_fields)
            else:
                detail = "response is not valid JSON"
            messages = [
                SystemMessage(content=RESEARCHER_SYSTEM),
                HumanMessage(content=(
                    f"Original strategy request:\n{prompt}\n\n"
                    f"Correction: the previous response did not match the required JSON schema ({detail}). "
                    "Return a fresh JSON object with exactly the required fields and scalar parameter values."
                )),
            ]
        except Exception as exc:
            return {
                "task_id": task_id,
                "workflow_error": f"Research hypothesis generation failed ({type(exc).__name__})",
                "failure_stage": "researcher",
                "iteration_log": ["[researcher] hypothesis generation failed"],
            }

    else:
        return {
            "task_id": task_id,
            "workflow_error": "Research hypothesis generation failed",
            "failure_stage": "researcher",
            "iteration_log": ["[researcher] hypothesis generation failed after bounded retries"],
        }

    if settings.enable_crdt_sync:
        crdt = SwarmStateCRDT(settings.redis_url, settings.crdt_node_id or None)
        crdt.update_register(task_id, "hypothesis", hypothesis.model_dump())
        crdt.publish_for_sync(task_id)

    return {
        "task_id": task_id,
        "hypothesis": hypothesis,
        "iteration_log": [
            f"[researcher] {('Refining strategy, attempt ' + str(iteration + 1) + ' of ' + str(max_iterations)) if iteration else 'Developing strategy idea'}"
        ],
    }

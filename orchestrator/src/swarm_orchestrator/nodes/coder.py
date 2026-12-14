"""REQ-1.2: Coder Node — generate C++ strategy conforming to StrategyInterface.hpp."""

from __future__ import annotations

import logging
import re

from langchain_core.messages import HumanMessage, SystemMessage

from swarm_orchestrator.broker.crdt_state import SwarmStateCRDT
from swarm_orchestrator.broker.redis_cache import AgentMemoryCache
from swarm_orchestrator.config import Settings
from swarm_orchestrator.llm_factory import create_llm
from swarm_orchestrator.job_progress import set_current_stage
from swarm_orchestrator.llm_invocation import invoke_with_deadline
from swarm_orchestrator.prompts import CODER_SYSTEM
from swarm_orchestrator.state import SwarmState

logger = logging.getLogger(__name__)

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


def _strip_fences(text: str) -> str:
    lines = text.strip().splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines)


def _satisfies_strategy_contract(source: str) -> bool:
    required_patterns = (
        r'#\s*include\s*["<]StrategyInterface\.hpp[">]',
        r'public\s+(?:swarm\s*::\s*)?StrategyInterface\b',
        r'\bon_init\s*\(',
        r'\bon_market\s*\(',
        r'\bon_fill\s*\(',
        r'\bfinalize\s*\(',
        r'extern\s+"C"\s+swarm\s*::\s*StrategyInterface\s*\*\s*create_strategy\s*\(',
    )
    return bool(source.strip()) and all(re.search(pattern, source) for pattern in required_patterns)


def coder_node(state: SwarmState, settings: Settings) -> dict:
    task_id = state.get("task_id", "")
    set_current_stage(task_id, "coder")
    crdt = None
    if settings.enable_crdt_sync:
        crdt = SwarmStateCRDT(settings.redis_url, settings.crdt_node_id or None)
        crdt.subscribe_sync(task_id)

    cache = AgentMemoryCache(settings.redis_url)
    history = (crdt.format_iteration_log(task_id) if crdt else "") or cache.format_for_prompt(task_id)

    hypothesis_text = ""
    hypothesis = state.get("hypothesis")
    if hypothesis:
        hypothesis_text = hypothesis.model_dump_json(indent=2)
    else:
        return {
            "workflow_error": "Coder requires a validated strategy hypothesis",
            "failure_stage": "coder",
            "iteration_log": ["[coder] missing strategy hypothesis"],
        }

    reflection = ""
    if state.get("reflection_notes"):
        reflection = f"\n\nFix these issues from the evaluator:\n{state['reflection_notes']}"
    outcome = state.get("outcome")
    if outcome and outcome.stderr:
        reflection += f"\n\nCompiler/runtime stderr:\n{outcome.stderr[:4000]}"

    source = ""
    try:
        human_prompt = (
            f"Original user requirements:\n{state.get('user_prompt', '')}\n\n"
            f"Structured hypothesis:\n{hypothesis_text}\n\n"
            f"Previous evaluation feedback:\n{reflection}\n\n{history}"
        )
        for attempt in range(2):
            response = invoke_with_deadline(
                lambda: create_llm(settings),
                [
                    SystemMessage(content=CODER_SYSTEM),
                    HumanMessage(content=human_prompt),
                ],
                settings.llm_request_timeout_sec,
            )
            source = _strip_fences(_extract_text(response.content))
            if _satisfies_strategy_contract(source):
                break
            human_prompt += (
                "\n\nYour previous response failed the required interface contract. Regenerate the complete "
                "source and ensure it includes #include \"StrategyInterface.hpp\", a class publicly "
                "inheriting swarm::StrategyInterface with on_init, on_market, on_fill, and finalize, and "
                "the factory extern \"C\" swarm::StrategyInterface* create_strategy(). Return source only."
            )
    except Exception as exc:
        logger.warning("Strategy generation failed (%s)", type(exc).__name__)
        return {
            "workflow_error": f"C++ strategy generation failed: {exc}",
            "failure_stage": "coder",
            "iteration_log": ["[coder] strategy generation failed"],
        }

    if not _satisfies_strategy_contract(source):
        return {
            "workflow_error": "Generated C++ does not satisfy the StrategyInterface contract",
            "failure_stage": "coder",
            "iteration_log": ["[coder] generated strategy failed contract validation"],
        }

    iteration = state.get("iteration", 0)

    if crdt:
        crdt.update_register(task_id, "strategy_source", source)
        crdt.append_iteration(task_id, {
            "iteration": iteration,
            "status": "coded",
            "notes": f"Generated strategy for {hypothesis.name}",
        })
        crdt.publish_for_sync(task_id)

    cache.append_iteration(task_id, {
        "iteration": iteration,
        "status": "coded",
        "notes": f"Generated strategy for {hypothesis.name}",
    })

    return {
        "strategy_source": source,
        "iteration": iteration + 1,
        "iteration_log": [f"[coder] Preparing strategy attempt {iteration + 1}"],
    }

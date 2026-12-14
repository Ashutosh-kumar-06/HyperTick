import unittest
import json
from unittest.mock import patch

from swarm_orchestrator.config import Settings
from swarm_orchestrator.nodes.coder import coder_node
from swarm_orchestrator.nodes.researcher import researcher_node
from swarm_orchestrator.state import StrategyHypothesis


class AgentNodeTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(enable_crdt_sync=False)

    @patch("swarm_orchestrator.nodes.researcher.create_llm", side_effect=RuntimeError("LLM offline"))
    def test_researcher_returns_explicit_failure_without_unrelated_fallback(self, _create_llm):
        result = researcher_node({"user_prompt": "trade only when volatility is low"}, self.settings)
        self.assertEqual(result["failure_stage"], "researcher")
        self.assertIn("RuntimeError", result["workflow_error"])
        self.assertNotIn("hypothesis", result)

    @patch("swarm_orchestrator.nodes.researcher.create_llm")
    def test_researcher_retries_once_when_json_schema_is_invalid(self, create_llm):
        create_llm.return_value.invoke.side_effect = [
            type("Response", (), {"content": json.dumps({
                "name": "crossover", "description": "Compare short and long averages",
                "parameters": {"lookback": [5, 20]}, "symbols": ["SPY"],
                "assumptions": [], "missing_information": [], "fully_specified": True,
            })})(),
            type("Response", (), {"content": json.dumps({
                "name": "crossover", "description": "Compare short and long averages",
                "parameters": {"short_window": 5, "long_window": 20}, "symbols": ["SPY"],
                "assumptions": [], "missing_information": [], "fully_specified": True,
            })})(),
        ]
        result = researcher_node({"user_prompt": "Use a moving-average crossover"}, self.settings)
        self.assertEqual(result["hypothesis"].parameters, {"short_window": 5, "long_window": 20})
        self.assertEqual(create_llm.return_value.invoke.call_count, 2)
        self.assertIn("scalar parameter values", create_llm.return_value.invoke.call_args.args[0][1].content)

    @patch("swarm_orchestrator.nodes.coder.AgentMemoryCache")
    @patch("swarm_orchestrator.nodes.coder.create_llm", side_effect=RuntimeError("LLM offline"))
    def test_coder_returns_generation_failure(self, _create_llm, cache_type):
        result = coder_node({
            "task_id": "job-1",
            "user_prompt": "Use an RSI mean reversion rule",
            "hypothesis": StrategyHypothesis(name="RSI", description="Buy oversold, sell recovered"),
        }, self.settings)
        self.assertEqual(result["failure_stage"], "coder")
        self.assertIn("LLM offline", result["workflow_error"])
        cache_type.return_value.append_iteration.assert_not_called()

    @patch("swarm_orchestrator.nodes.coder.AgentMemoryCache")
    @patch("swarm_orchestrator.nodes.coder.create_llm")
    def test_coder_rejects_placeholder_and_incomplete_code(self, create_llm, cache_type):
        create_llm.return_value.invoke.return_value.content = "int main() { return 0; }"
        result = coder_node({
            "task_id": "job-2",
            "user_prompt": "Use RSI",
            "hypothesis": StrategyHypothesis(name="RSI", description="Buy oversold"),
        }, self.settings)
        self.assertIn("does not satisfy", result["workflow_error"])
        self.assertEqual(result["failure_stage"], "coder")
        cache_type.return_value.append_iteration.assert_not_called()

    @patch("swarm_orchestrator.nodes.coder.AgentMemoryCache")
    @patch("swarm_orchestrator.nodes.coder.create_llm")
    def test_coder_passes_prompt_hypothesis_and_prior_feedback(self, create_llm, cache_type):
        source = '''#include "StrategyInterface.hpp"
class Generated : public swarm::StrategyInterface {
void on_init(double,double,double) override {}
std::vector<swarm::SignalEvent> on_market(const swarm::MarketEvent&) override { return {}; }
void on_fill(const swarm::FillEvent&) override {}
swarm::StrategyMetrics finalize() override { return {}; }
};
extern "C" swarm::StrategyInterface* create_strategy() { return new Generated(); }
'''
        create_llm.return_value.invoke.return_value.content = source
        cache_type.return_value.format_for_prompt.return_value = "prior attempt context"
        result = coder_node({
            "task_id": "job-3",
            "user_prompt": "Avoid trading around earnings",
            "hypothesis": StrategyHypothesis(name="event filter", description="Avoid earnings"),
            "reflection_notes": "Check earnings calendar condition",
        }, self.settings)
        self.assertEqual(result["strategy_source"], source.strip())
        human_message = create_llm.return_value.invoke.call_args.args[0][1]
        self.assertIn("Avoid trading around earnings", human_message.content)
        self.assertIn("Structured hypothesis", human_message.content)
        self.assertIn("Check earnings calendar condition", human_message.content)


if __name__ == "__main__":
    unittest.main()

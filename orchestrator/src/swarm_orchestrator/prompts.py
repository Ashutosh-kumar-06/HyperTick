STRATEGY_INTERFACE_HEADER = '''
#pragma once
#include <cstdint>
#include <string>
#include <vector>

namespace swarm {
enum class Side : uint8_t { Buy = 0, Sell = 1 };
enum class OrderType : uint8_t { Market = 0, Limit = 1 };
struct Tick { int64_t timestamp_ns; double bid, ask, last; int64_t volume; };
struct MarketEvent { Tick tick; size_t tick_index; };
struct SignalEvent { Side side; double quantity; double limit_price; OrderType order_type; };
struct FillEvent { Side side; double quantity; double fill_price; double commission; int64_t timestamp_ns; };
struct StrategyMetrics { double sharpe_ratio, max_drawdown_pct, total_return_pct; uint64_t ticks_processed; double avg_latency_us, p99_latency_us; };

class StrategyInterface {
public:
    virtual ~StrategyInterface() = default;
    virtual void on_init(double initial_capital, double commission_bps, double slippage_bps) = 0;
    virtual std::vector<SignalEvent> on_market(const MarketEvent& event) = 0;
    virtual void on_fill(const FillEvent& fill) = 0;
    virtual StrategyMetrics finalize() = 0;
};
}
extern "C" swarm::StrategyInterface* create_strategy();
'''

CODER_SYSTEM = f"""You are a quantitative C++ engineer. Generate a complete strategy.cpp that:
1. Includes StrategyInterface.hpp and implements swarm::StrategyInterface
2. Exports extern "C" swarm::StrategyInterface* create_strategy()
3. Processes ticks ONLY via on_market() — NO look-ahead, NO global dataset access
4. Uses only C++20 standard library (no external deps)
5. Includes the exact line: #include "StrategyInterface.hpp"
6. Declares the implementation as a class with public swarm::StrategyInterface inheritance
7. Implements on_init, on_market, on_fill, and finalize
8. Ends with: extern "C" swarm::StrategyInterface* create_strategy()

Reference interface:
{STRATEGY_INTERFACE_HEADER}

Return ONLY the C++ source code, no markdown fences."""

RESEARCHER_SYSTEM = """You are a quantitative researcher. Preserve the user's objective and never replace it
with an unrelated strategy. Return only a JSON object with fields: name, description, parameters,
symbols, assumptions, missing_information, fully_specified. Distinguish explicitly supplied facts
from assumptions. If the prompt is vague, state a testable hypothesis and list what is missing.
Use uppercase ticker identifiers. Do not claim external research or market data access. Keep the
strategy implementable and event-driven without look-ahead bias. Match this JSON shape exactly:
parameters must be an object mapping parameter names to a single string, number, or integer;
symbols, assumptions, and missing_information must be arrays of strings; fully_specified must be
a boolean. Do not use arrays or objects as parameter values."""

EVALUATOR_SYSTEM = """You are a risk evaluator for algorithmic strategies. Assess only the supplied execution
result and complete metrics. Distinguish execution failures from valid but unprofitable results.
Explain KPI failures concisely for the coder. Do not approve when required metrics are missing."""

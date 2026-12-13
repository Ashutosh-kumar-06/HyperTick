#pragma once

#include "ColumnarTickStore.hpp"
#include "OrderMatchingSimulator.hpp"
#include "StrategyInterface.hpp"

#include <chrono>
#include <dlfcn.h>
#include <memory>
#include <string>
#include <vector>

namespace swarm {

struct EngineConfig {
    std::string dataset_path;
    std::string strategy_lib_path;
    double initial_capital{100'000.0};
    double commission_bps{1.0};
    double slippage_bps{0.5};
    /// Simplified fill assumption: fraction of reported total tick volume available to this simulator.
    double liquidity_participation_rate{0.1};
    double max_position_qty{10'000.0};
    /// Excess return subtracted from each observed equity-return period.
    double risk_free_rate_per_period{0.0};
    /// Zero leaves Sharpe unannualized; otherwise this is the observed return periods per year.
    double return_periods_per_year{0.0};
    size_t batch_size{ColumnarTickStore::kDefaultBatchSize};
    /// Sample per-tick latency every N ticks (0 = disable sampling for max throughput).
    size_t latency_sample_stride{1000};
    bool use_builtin_noop{false};
    bool capture_analytics{false};
};

struct EquityPoint {
    int64_t timestamp_ns{0};
    double equity{0.0};
    double drawdown_pct{0.0};
    double cumulative_return_pct{0.0};
};

struct TradePnlBucket {
    double lower_bound{0.0};
    double upper_bound{0.0};
    uint64_t count{0};
};

struct DailyReturnPoint {
    int64_t day_start_ns{0};
    double return_pct{0.0};
};

struct EngineResult {
    StrategyMetrics metrics;
    bool success{false};
    std::string error;
    double elapsed_ms{0.0};
    double ticks_per_second{0.0};
    double win_rate_pct{0.0};
    double average_trade_pnl{0.0};
    double profit_factor{0.0};
    bool has_trade_statistics{false};
    bool has_profit_factor{false};
    double annualized_return_pct{0.0};
    bool has_annualized_return{false};
    uint64_t winning_trades{0};
    uint64_t losing_trades{0};
    std::vector<EquityPoint> equity_curve;
    std::vector<TradePnlBucket> trade_pnl_histogram;
    std::vector<DailyReturnPoint> daily_returns;
};

/// REQ-3.2: Monolithic event loop — Tick → Market → Strategy → Signal → OMS → Fill
class BacktestEngine {
public:
    explicit BacktestEngine(EngineConfig config);

    EngineResult run();

private:
    EngineConfig config_;
};

std::unique_ptr<StrategyInterface> load_strategy(const std::string& lib_path, std::string& error);

/// Run benchmark with built-in NoOp strategy (target: 2M ticks/sec).
EngineResult run_benchmark(const std::string& dataset_path, size_t batch_size = ColumnarTickStore::kDefaultBatchSize);
EngineResult run_strategy_benchmark(
    const std::string& dataset_path,
    const std::string& strategy_lib_path,
    size_t batch_size = ColumnarTickStore::kDefaultBatchSize);

}  // namespace swarm

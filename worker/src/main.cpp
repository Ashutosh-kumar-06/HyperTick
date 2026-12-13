#include "BacktestEngine.hpp"

#include <iostream>
#include <string>

int main(int argc, char* argv[]) {
    if (argc < 3) {
        std::cerr << "Usage: swarm_worker <dataset.arrow> <strategy.so> [commission_bps] [slippage_bps] [risk_free_rate_per_period] [return_periods_per_year]\n";
        return 1;
    }

    swarm::EngineConfig config;
    config.dataset_path = argv[1];
    config.strategy_lib_path = argv[2];
    if (argc > 3) {
        config.commission_bps = std::stod(argv[3]);
    }
    if (argc > 4) {
        config.slippage_bps = std::stod(argv[4]);
    }
    if (argc > 5) {
        config.risk_free_rate_per_period = std::stod(argv[5]);
    }
    if (argc > 6) {
        config.return_periods_per_year = std::stod(argv[6]);
    }
    config.capture_analytics = true;

    swarm::BacktestEngine engine(std::move(config));
    auto result = engine.run();

    if (!result.success) {
        std::cerr << result.error << "\n";
        return 2;
    }

    const auto& m = result.metrics;
    std::cout << "{"
              << "\"sharpe_ratio\":" << m.sharpe_ratio << ","
              << "\"max_drawdown_pct\":" << m.max_drawdown_pct << ","
              << "\"total_return_pct\":" << m.total_return_pct << ","
              << "\"ticks_processed\":" << m.ticks_processed << ","
              << "\"completed_trades\":" << m.completed_trades << ","
              << "\"avg_latency_us\":" << m.avg_latency_us << ","
              << "\"p50_latency_us\":" << m.p50_latency_us << ","
              << "\"p95_latency_us\":" << m.p95_latency_us << ","
              << "\"p99_latency_us\":" << m.p99_latency_us << ","
              << "\"elapsed_ms\":" << result.elapsed_ms << ","
              << "\"ticks_per_second\":" << result.ticks_per_second;
    if (result.has_annualized_return) {
        std::cout << ",\"annualized_return_pct\":" << result.annualized_return_pct;
    }
    if (result.has_trade_statistics) {
        std::cout << ",\"win_rate_pct\":" << result.win_rate_pct
                  << ",\"average_trade_pnl\":" << result.average_trade_pnl
                  << ",\"winning_trades\":" << result.winning_trades
                  << ",\"losing_trades\":" << result.losing_trades;
        if (result.has_profit_factor) std::cout << ",\"profit_factor\":" << result.profit_factor;
    }
    std::cout << ",\"equity_curve\":[";
    for (size_t i = 0; i < result.equity_curve.size(); ++i) {
        const auto& point = result.equity_curve[i];
        if (i) std::cout << ',';
        std::cout << "{\"timestamp_ns\":" << point.timestamp_ns
                  << ",\"equity\":" << point.equity
                  << ",\"drawdown_pct\":" << point.drawdown_pct
                  << ",\"cumulative_return_pct\":" << point.cumulative_return_pct << '}';
    }
    std::cout << "],\"trade_pnl_histogram\":[";
    for (size_t i = 0; i < result.trade_pnl_histogram.size(); ++i) {
        const auto& bucket = result.trade_pnl_histogram[i];
        if (i) std::cout << ',';
        std::cout << "{\"lower_bound\":" << bucket.lower_bound
                  << ",\"upper_bound\":" << bucket.upper_bound
                  << ",\"count\":" << bucket.count << '}';
    }
    std::cout << "],\"daily_returns\":[";
    for (size_t i = 0; i < result.daily_returns.size(); ++i) {
        const auto& point = result.daily_returns[i];
        if (i) std::cout << ',';
        std::cout << "{\"day_start_ns\":" << point.day_start_ns
                  << ",\"return_pct\":" << point.return_pct << '}';
    }
    std::cout << "]}\n";

    return 0;
}

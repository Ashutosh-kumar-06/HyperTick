#include "BacktestEngine.hpp"
#include "NoOpStrategy.hpp"
#include "SimdMetrics.hpp"

#include <algorithm>
#include <cmath>
#include <numeric>
#include <array>
#include <vector>

namespace swarm {

std::unique_ptr<StrategyInterface> load_strategy(const std::string& lib_path, std::string& error) {
    void* handle = dlopen(lib_path.c_str(), RTLD_NOW);
    if (!handle) {
        error = dlerror();
        return nullptr;
    }

    auto* factory = reinterpret_cast<StrategyInterface* (*)()>(dlsym(handle, "create_strategy"));
    if (!factory) {
        error = dlerror();
        dlclose(handle);
        return nullptr;
    }

    return std::unique_ptr<StrategyInterface>(factory());
}

namespace {

void build_returns(const std::vector<double>& equity, std::vector<double>& returns) {
    returns.clear();
    if (equity.size() < 2) {
        return;
    }
    returns.reserve(equity.size() - 1);
    for (size_t i = 1; i < equity.size(); ++i) {
        if (std::isfinite(equity[i - 1]) && std::isfinite(equity[i]) && equity[i - 1] > 0.0) {
            returns.push_back((equity[i] - equity[i - 1]) / equity[i - 1]);
        }
    }
}

double finite_or_zero(double value) {
    return std::isfinite(value) ? value : 0.0;
}

double percentile(const std::vector<double>& sorted_values, double fraction) {
    if (sorted_values.empty()) {
        return 0.0;
    }
    const size_t rank = static_cast<size_t>(std::ceil(fraction * static_cast<double>(sorted_values.size())));
    return sorted_values[std::max<size_t>(1, rank) - 1];
}

EngineResult finalize_result(
    StrategyInterface& strategy,
    OrderMatchingSimulator& oms,
    const ColumnarTickStore& store,
    double initial_capital,
    const EngineConfig& config,
    double elapsed_ms,
    std::vector<double>& latencies_us) {
    EngineResult result;

    auto metrics = strategy.finalize();
    metrics.ticks_processed = store.size();
    metrics.completed_trades = oms.completed_trades();

    if (!latencies_us.empty()) {
        metrics.avg_latency_us =
            std::accumulate(latencies_us.begin(), latencies_us.end(), 0.0) /
            static_cast<double>(latencies_us.size());

        std::vector<double> sorted = latencies_us;
        std::sort(sorted.begin(), sorted.end());
        metrics.p50_latency_us = percentile(sorted, 0.50);
        metrics.p95_latency_us = percentile(sorted, 0.95);
        metrics.p99_latency_us = percentile(sorted, 0.99);
    }

    const auto& equity = oms.equity_curve();
    std::vector<double> returns;
    build_returns(equity, returns);
    metrics.sharpe_ratio = SimdMetrics::compute_sharpe(
        returns,
        config.risk_free_rate_per_period,
        config.return_periods_per_year);
    metrics.max_drawdown_pct = SimdMetrics::compute_max_drawdown(equity);
    if (!equity.empty() && initial_capital > 0.0) {
        metrics.total_return_pct =
            ((equity.back() - initial_capital) / initial_capital) * 100.0;
    }

    metrics.sharpe_ratio = finite_or_zero(metrics.sharpe_ratio);
    metrics.max_drawdown_pct = finite_or_zero(metrics.max_drawdown_pct);
    metrics.total_return_pct = finite_or_zero(metrics.total_return_pct);
    metrics.avg_latency_us = finite_or_zero(metrics.avg_latency_us);
    metrics.p50_latency_us = finite_or_zero(metrics.p50_latency_us);
    metrics.p95_latency_us = finite_or_zero(metrics.p95_latency_us);
    metrics.p99_latency_us = finite_or_zero(metrics.p99_latency_us);

    result.metrics = metrics;
    result.elapsed_ms = elapsed_ms;
    if (elapsed_ms > 0) {
        result.ticks_per_second = (static_cast<double>(store.size()) / elapsed_ms) * 1000.0;
    }
    const auto& trade_pnls = oms.completed_trade_pnls();
    if (!trade_pnls.empty()) {
        result.has_trade_statistics = true;
        double positive_sum = 0.0;
        double negative_sum = 0.0;
        double pnl_sum = 0.0;
        double minimum = trade_pnls.front();
        double maximum = trade_pnls.front();
        for (double pnl : trade_pnls) {
            pnl_sum += pnl;
            minimum = std::min(minimum, pnl);
            maximum = std::max(maximum, pnl);
            if (pnl > 0.0) {
                positive_sum += pnl;
                ++result.winning_trades;
            } else if (pnl < 0.0) {
                negative_sum += pnl;
                ++result.losing_trades;
            }
        }
        result.win_rate_pct = static_cast<double>(result.winning_trades) * 100.0 /
            static_cast<double>(trade_pnls.size());
        result.average_trade_pnl = pnl_sum / static_cast<double>(trade_pnls.size());
        if (negative_sum < 0.0) {
            result.has_profit_factor = true;
            result.profit_factor = positive_sum / -negative_sum;
        }

        constexpr size_t bucket_count = 16;
        std::array<uint64_t, bucket_count> counts{};
        const double span = maximum - minimum;
        for (double pnl : trade_pnls) {
            const size_t index = span > 0.0
                ? std::min(bucket_count - 1, static_cast<size_t>((pnl - minimum) / span * bucket_count))
                : 0;
            ++counts[index];
        }
        for (size_t index = 0; index < bucket_count; ++index) {
            if (counts[index] == 0) continue;
            const double lower = span > 0.0 ? minimum + span * index / bucket_count : minimum;
            const double upper = span > 0.0 ? minimum + span * (index + 1) / bucket_count : maximum;
            result.trade_pnl_histogram.push_back({lower, upper, counts[index]});
        }
    }
    if (config.return_periods_per_year > 0.0 && metrics.total_return_pct > -100.0 && store.size() > 0) {
        const double total_return = metrics.total_return_pct / 100.0;
        result.annualized_return_pct =
            (std::pow(1.0 + total_return, config.return_periods_per_year / static_cast<double>(store.size())) - 1.0) * 100.0;
        result.has_annualized_return = std::isfinite(result.annualized_return_pct);
    }
    if (config.capture_analytics && !equity.empty() && store.size() > 0) {
        constexpr size_t max_curve_points = 500;
        const size_t stride = std::max<size_t>(1, (equity.size() - 1 + max_curve_points - 2) / (max_curve_points - 1));
        double peak = equity.front();
        result.equity_curve.push_back({store.tick_at(0).timestamp_ns, equity.front(), 0.0, 0.0});
        int64_t current_day = -1;
        double day_last_equity = equity.front();
        double previous_day_close = equity.front();
        for (size_t index = 1; index < equity.size(); ++index) {
            const auto tick = store.tick_at(index - 1);
            const double value = equity[index];
            peak = std::max(peak, value);
            const int64_t day = tick.timestamp_ns / 86'400'000'000'000LL;
            if (current_day == -1) current_day = day;
            if (day != current_day) {
                if (previous_day_close > 0.0) {
                    result.daily_returns.push_back({current_day * 86'400'000'000'000LL,
                        ((day_last_equity / previous_day_close) - 1.0) * 100.0});
                }
                previous_day_close = day_last_equity;
                current_day = day;
            }
            day_last_equity = value;
            if (index % stride == 0 || index == equity.size() - 1) {
                result.equity_curve.push_back({
                    tick.timestamp_ns,
                    value,
                    peak > 0.0 ? ((peak - value) / peak) * 100.0 : 0.0,
                    initial_capital > 0.0 ? ((value - initial_capital) / initial_capital) * 100.0 : 0.0,
                });
            }
        }
        if (previous_day_close > 0.0 && !result.equity_curve.empty()) {
            result.daily_returns.push_back({current_day * 86'400'000'000'000LL,
                ((day_last_equity / previous_day_close) - 1.0) * 100.0});
        }
    }
    result.success = true;
    return result;
}

}  // namespace

BacktestEngine::BacktestEngine(EngineConfig config) : config_(std::move(config)) {}

EngineResult BacktestEngine::run() {
    EngineResult result;

    if (!std::isfinite(config_.initial_capital) || config_.initial_capital <= 0.0 ||
        !std::isfinite(config_.risk_free_rate_per_period) ||
        !std::isfinite(config_.return_periods_per_year) || config_.return_periods_per_year < 0.0) {
        result.error = "Invalid capital or return-metric configuration";
        return result;
    }

    ColumnarTickStore store(config_.dataset_path);
    if (!store.valid()) {
        result.error = "Failed to load Arrow dataset '" + config_.dataset_path + "': " + store.error();
        return result;
    }

    std::unique_ptr<StrategyInterface> owned_strategy;
    StrategyInterface* strategy = nullptr;

    if (config_.use_builtin_noop) {
        owned_strategy = std::make_unique<NoOpStrategy>();
        strategy = owned_strategy.get();
    } else {
        std::string load_error;
        owned_strategy = load_strategy(config_.strategy_lib_path, load_error);
        if (!owned_strategy) {
            result.error = "Failed to load strategy library: " + load_error;
            return result;
        }
        strategy = owned_strategy.get();
    }

    strategy->on_init(config_.initial_capital, config_.commission_bps, config_.slippage_bps);
    OrderMatchingSimulator oms(
        config_.commission_bps,
        config_.slippage_bps,
        config_.initial_capital,
        config_.liquidity_participation_rate,
        config_.max_position_qty);

    const size_t batch = std::max(size_t{1}, config_.batch_size);
    const size_t stride = config_.latency_sample_stride;

    std::vector<double> latencies_us;
    if (stride > 0) {
        latencies_us.reserve(store.size() / stride + 1);
    }

    const auto t0 = std::chrono::steady_clock::now();

    for (size_t batch_start = 0; batch_start < store.size(); batch_start += batch) {
        const size_t batch_end = std::min(batch_start + batch, store.size());
        store.prefetch_batch(batch_end, batch);

        for (size_t i = batch_start; i < batch_end; ++i) {
            const bool sample = stride > 0 && (i % stride == 0);
            std::chrono::steady_clock::time_point tick_start;
            if (sample) {
                tick_start = std::chrono::steady_clock::now();
            }

            const Tick tick = store.tick_at(i);
            MarketEvent market{tick, i};
            auto signals = strategy->on_market(market);
            auto fills = oms.process_signals(signals, tick, tick.timestamp_ns);

            for (const auto& fill : fills) {
                strategy->on_fill(fill);
            }
            for (const auto& update : oms.order_updates()) {
                strategy->on_order_update(update);
            }

            if (sample) {
                const auto tick_end = std::chrono::steady_clock::now();
                latencies_us.push_back(
                    std::chrono::duration<double, std::micro>(tick_end - tick_start).count());
            }
        }
    }

    const auto t1 = std::chrono::steady_clock::now();
    const double elapsed_ms = std::chrono::duration<double, std::milli>(t1 - t0).count();

    return finalize_result(*strategy, oms, store, config_.initial_capital, config_, elapsed_ms, latencies_us);
}

EngineResult run_benchmark(const std::string& dataset_path, size_t batch_size) {
    EngineConfig config;
    config.dataset_path = dataset_path;
    config.use_builtin_noop = true;
    config.batch_size = batch_size;
    config.latency_sample_stride = 1000;
    return BacktestEngine(std::move(config)).run();
}

EngineResult run_strategy_benchmark(
    const std::string& dataset_path,
    const std::string& strategy_lib_path,
    size_t batch_size) {
    EngineConfig config;
    config.dataset_path = dataset_path;
    config.strategy_lib_path = strategy_lib_path;
    config.batch_size = batch_size;
    config.latency_sample_stride = 1000;
    return BacktestEngine(std::move(config)).run();
}

}  // namespace swarm

#include "OrderMatchingSimulator.hpp"
#include "SimdMetrics.hpp"

#include <cmath>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

void expect(bool condition, const std::string& message) {
    if (!condition) {
        throw std::runtime_error(message);
    }
}

void near(double actual, double expected, double tolerance, const std::string& message) {
    expect(std::isfinite(actual) && std::abs(actual - expected) <= tolerance, message);
}

void test_initial_equity_and_drawdown() {
    swarm::OrderMatchingSimulator oms(0.0, 0.0, 100'000.0);
    expect(oms.equity_curve().size() == 1, "equity begins with one initial-capital point");
    near(oms.equity_curve().front(), 100'000.0, 1e-9, "initial equity equals starting capital");

    const std::vector<double> equity{100'000.0, 110'000.0, 90'000.0, 105'000.0};
    near(
        swarm::SimdMetrics::compute_max_drawdown(equity),
        (20'000.0 / 110'000.0) * 100.0,
        1e-12,
        "drawdown includes the peak-to-trough decline after initial capital");
}

void test_sharpe_uses_excess_returns_and_configured_annualization() {
    const std::vector<double> returns{0.01, 0.02, 0.03};
    const double expected = ((0.02 - 0.005) / 0.01) * std::sqrt(252.0);
    near(swarm::SimdMetrics::compute_sharpe(returns, 0.005, 252.0), expected, 1e-10, "excess-return Sharpe");
    near(swarm::SimdMetrics::compute_sharpe(returns, 0.005), 1.5, 1e-12, "unannualized Sharpe by default");
}

void test_empty_zero_variance_and_non_finite_inputs_are_safe() {
    expect(swarm::SimdMetrics::compute_sharpe({}) == 0.0, "empty Sharpe is zero");
    expect(swarm::SimdMetrics::compute_sharpe({0.01}) == 0.0, "one-observation Sharpe is zero");
    expect(swarm::SimdMetrics::compute_sharpe({0.01, 0.01, 0.01}) == 0.0, "zero-variance Sharpe is zero");
    expect(swarm::SimdMetrics::compute_sharpe({0.01, std::numeric_limits<double>::infinity()}) == 0.0,
           "non-finite returns do not produce a non-finite metric");
    expect(swarm::SimdMetrics::compute_max_drawdown({100.0, std::numeric_limits<double>::quiet_NaN()}) == 0.0,
           "non-finite equity does not produce a non-finite drawdown");
}

void test_simd_reductions_match_scalar_reference() {
    const std::vector<double> values{-0.12, 0.03, 0.08, -0.02, 0.11, 0.05, -0.04, 0.07, 0.01};
    const double scalar_sum = swarm::SimdMetrics::sum_scalar(values.data(), values.size());
    const double mean = scalar_sum / static_cast<double>(values.size());
    const double simd_sum = swarm::SimdMetrics::sum(values.data(), values.size());
    const double scalar_variance = swarm::SimdMetrics::variance_scalar(values.data(), values.size(), mean);
    const double simd_variance = swarm::SimdMetrics::variance(values.data(), values.size(), mean);
    near(simd_sum, scalar_sum, 1e-12, "SIMD sum agrees with scalar reference");
    near(simd_variance, scalar_variance, 1e-12, "SIMD variance agrees with scalar reference");
    near(
        swarm::SimdMetrics::compute_sharpe(values, 0.001, 252.0),
        swarm::SimdMetrics::compute_sharpe_scalar(values, 0.001, 252.0),
        1e-10,
        "SIMD Sharpe agrees with scalar reference");
}

}  // namespace

int main() {
    try {
        test_initial_equity_and_drawdown();
        test_sharpe_uses_excess_returns_and_configured_annualization();
        test_empty_zero_variance_and_non_finite_inputs_are_safe();
        test_simd_reductions_match_scalar_reference();
    } catch (const std::exception& exc) {
        std::cerr << "metrics test failed: " << exc.what() << '\n';
        return EXIT_FAILURE;
    }
    std::cout << "metrics tests passed\n";
    return EXIT_SUCCESS;
}

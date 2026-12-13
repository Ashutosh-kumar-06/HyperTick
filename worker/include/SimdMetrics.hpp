#pragma once

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <vector>

#if defined(__AVX2__)
#include <immintrin.h>
#define SWARM_HAS_AVX2 1
#endif

namespace swarm {

/// SIMD-accelerated post-loop metrics. Sharpe uses one return per observation;
/// annualization is applied only when the caller supplies periods per year.
class SimdMetrics {
public:
    static double sum(const double* data, size_t n) {
#ifdef SWARM_HAS_AVX2
        return sum_avx2(data, n);
#else
        return sum_scalar(data, n);
#endif
    }

    static double variance(const double* data, size_t n, double mean) {
#ifdef SWARM_HAS_AVX2
        return variance_avx2(data, n, mean);
#else
        return variance_scalar(data, n, mean);
#endif
    }

    static double compute_sharpe(
        const std::vector<double>& returns,
        double risk_free_rate_per_period = 0.0,
        double periods_per_year = 0.0) {
        if (returns.size() < 2 || !std::isfinite(risk_free_rate_per_period) ||
            !std::isfinite(periods_per_year) || periods_per_year < 0.0 ||
            !all_finite(returns)) {
            return 0.0;
        }
        const double mean = sum(returns.data(), returns.size()) / static_cast<double>(returns.size());
        const double var = variance(returns.data(), returns.size(), mean);
        if (!std::isfinite(mean) || !std::isfinite(var) || var <= 1e-24) {
            return 0.0;
        }
        const double annualization = periods_per_year > 0.0 ? std::sqrt(periods_per_year) : 1.0;
        const double value = ((mean - risk_free_rate_per_period) / std::sqrt(var)) * annualization;
        return std::isfinite(value) ? value : 0.0;
    }

    static double compute_sharpe_scalar(
        const std::vector<double>& returns,
        double risk_free_rate_per_period = 0.0,
        double periods_per_year = 0.0) {
        if (returns.size() < 2 || !std::isfinite(risk_free_rate_per_period) ||
            !std::isfinite(periods_per_year) || periods_per_year < 0.0 ||
            !all_finite(returns)) {
            return 0.0;
        }
        const double mean = sum_scalar(returns.data(), returns.size()) / static_cast<double>(returns.size());
        const double var = variance_scalar(returns.data(), returns.size(), mean);
        if (!std::isfinite(mean) || !std::isfinite(var) || var <= 1e-24) {
            return 0.0;
        }
        const double annualization = periods_per_year > 0.0 ? std::sqrt(periods_per_year) : 1.0;
        const double value = ((mean - risk_free_rate_per_period) / std::sqrt(var)) * annualization;
        return std::isfinite(value) ? value : 0.0;
    }

    static double compute_max_drawdown(const std::vector<double>& equity) {
        if (equity.empty() || !all_finite(equity) || equity.front() <= 0.0) {
            return 0.0;
        }
        double peak = equity.front();
        double max_dd = 0.0;
        for (double value : equity) {
            peak = std::max(peak, value);
            max_dd = std::max(max_dd, (peak - value) / peak);
        }
        return std::isfinite(max_dd) ? max_dd * 100.0 : 0.0;
    }

    static double sum_scalar(const double* data, size_t n) {
        double total = 0.0;
        for (size_t i = 0; i < n; ++i) {
            total += data[i];
        }
        return total;
    }

    static double variance_scalar(const double* data, size_t n, double mean) {
        double total = 0.0;
        for (size_t i = 0; i < n; ++i) {
            const double delta = data[i] - mean;
            total += delta * delta;
        }
        return n > 1 ? total / static_cast<double>(n - 1) : 0.0;
    }

private:
    static bool all_finite(const std::vector<double>& values) {
        return std::all_of(values.begin(), values.end(), [](double value) { return std::isfinite(value); });
    }

#ifdef SWARM_HAS_AVX2
    static double sum_avx2(const double* data, size_t n) {
        __m256d acc = _mm256_setzero_pd();
        size_t i = 0;
        for (; i + 4 <= n; i += 4) {
            acc = _mm256_add_pd(acc, _mm256_loadu_pd(data + i));
        }
        alignas(32) double tmp[4];
        _mm256_store_pd(tmp, acc);
        double total = tmp[0] + tmp[1] + tmp[2] + tmp[3];
        for (; i < n; ++i) {
            total += data[i];
        }
        return total;
    }

    static double variance_avx2(const double* data, size_t n, double mean) {
        const __m256d mean_v = _mm256_set1_pd(mean);
        __m256d acc = _mm256_setzero_pd();
        size_t i = 0;
        for (; i + 4 <= n; i += 4) {
            const __m256d delta = _mm256_sub_pd(_mm256_loadu_pd(data + i), mean_v);
            acc = _mm256_fmadd_pd(delta, delta, acc);
        }
        alignas(32) double tmp[4];
        _mm256_store_pd(tmp, acc);
        double total = tmp[0] + tmp[1] + tmp[2] + tmp[3];
        for (; i < n; ++i) {
            const double delta = data[i] - mean;
            total += delta * delta;
        }
        return n > 1 ? total / static_cast<double>(n - 1) : 0.0;
    }
#endif
};

}  // namespace swarm

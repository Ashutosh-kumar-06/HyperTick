#include "BacktestEngine.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <numeric>
#include <string>
#include <thread>
#include <vector>

#if defined(__linux__)
#include <sys/resource.h>
#endif

namespace {

double percentile(const std::vector<double>& values, double fraction) {
    if (values.empty()) {
        return 0.0;
    }
    auto sorted = values;
    std::sort(sorted.begin(), sorted.end());
    const size_t rank = static_cast<size_t>(std::ceil(fraction * static_cast<double>(sorted.size())));
    return sorted[std::max<size_t>(1, rank) - 1];
}

std::string cpu_model() {
#if defined(__linux__)
    std::ifstream cpuinfo("/proc/cpuinfo");
    std::string line;
    while (std::getline(cpuinfo, line)) {
        const auto separator = line.find(':');
        if (separator != std::string::npos && line.substr(0, separator).find("model name") != std::string::npos) {
            const auto first = line.find_first_not_of(" \t", separator + 1);
            return first == std::string::npos ? "unknown" : line.substr(first);
        }
    }
#endif
    return "unknown";
}

long total_memory_bytes() {
#if defined(__linux__)
    std::ifstream meminfo("/proc/meminfo");
    std::string key;
    long kilobytes = 0;
    std::string unit;
    while (meminfo >> key >> kilobytes >> unit) {
        if (key == "MemTotal:") {
            return kilobytes * 1024L;
        }
        std::string rest;
        std::getline(meminfo, rest);
    }
#endif
    return 0;
}

long peak_rss_bytes() {
#if defined(__linux__)
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) == 0) {
        return usage.ru_maxrss * 1024L;
    }
#endif
    return 0;
}

}  // namespace

int main(int argc, char* argv[]) {
    if (argc < 3) {
        std::cerr << "Usage: swarm_benchmark <noop|strategy> <dataset.arrow> [strategy.so] [repetitions] [batch_size]\n";
        return 1;
    }

    const std::string mode = argv[1];
    const std::string dataset = argv[2];
    std::string strategy;
    int repetitions_arg = 3;
    if (mode == "strategy") {
        if (argc < 4) {
            std::cerr << "strategy mode requires a strategy .so path\n";
            return 1;
        }
        strategy = argv[3];
        repetitions_arg = 4;
    } else if (mode != "noop") {
        std::cerr << "mode must be noop or strategy\n";
        return 1;
    }

    const size_t repetitions = argc > repetitions_arg ? static_cast<size_t>(std::stoul(argv[repetitions_arg])) : 5;
    const size_t batch_size = argc > repetitions_arg + 1
        ? static_cast<size_t>(std::stoul(argv[repetitions_arg + 1]))
        : swarm::ColumnarTickStore::kDefaultBatchSize;
    if (repetitions == 0 || repetitions > 100 || batch_size == 0) {
        std::cerr << "repetitions must be 1..100 and batch_size must be positive\n";
        return 1;
    }

    std::vector<double> run_durations_ms;
    run_durations_ms.reserve(repetitions);
    swarm::EngineResult last_result;
    size_t total_ticks = 0;
    double total_engine_ms = 0.0;
    const std::clock_t cpu_start = std::clock();
    const auto wall_start = std::chrono::steady_clock::now();

    for (size_t repetition = 0; repetition < repetitions; ++repetition) {
        const auto run_start = std::chrono::steady_clock::now();
        last_result = mode == "noop"
            ? swarm::run_benchmark(dataset, batch_size)
            : swarm::run_strategy_benchmark(dataset, strategy, batch_size);
        const auto run_end = std::chrono::steady_clock::now();
        if (!last_result.success) {
            std::cerr << last_result.error << '\n';
            return 2;
        }
        run_durations_ms.push_back(std::chrono::duration<double, std::milli>(run_end - run_start).count());
        total_engine_ms += last_result.elapsed_ms;
        total_ticks += last_result.metrics.ticks_processed;
    }

    const auto wall_end = std::chrono::steady_clock::now();
    const double wall_seconds = std::chrono::duration<double>(wall_end - wall_start).count();
    const double cpu_seconds = static_cast<double>(std::clock() - cpu_start) / CLOCKS_PER_SEC;
    const unsigned int logical_cores = std::max(1U, std::thread::hardware_concurrency());
    const double cpu_utilization = wall_seconds > 0.0
        ? (cpu_seconds / wall_seconds) * 100.0 / static_cast<double>(logical_cores)
        : 0.0;
    const double aggregate_tps = total_engine_ms > 0.0
        ? static_cast<double>(total_ticks) / (total_engine_ms / 1000.0)
        : 0.0;

    std::cout << std::setprecision(12)
              << "{\"benchmark\":\"" << (mode == "noop" ? "noop" : "strategy") << "\","
              << "\"dataset\":\"" << dataset << "\","
              << "\"ticks_per_repetition\":" << last_result.metrics.ticks_processed << ","
              << "\"repetitions\":" << repetitions << ","
              << "\"batch_size\":" << batch_size << ","
              << "\"total_processed_ticks\":" << total_ticks << ","
              << "\"aggregate_engine_duration_ms\":" << total_engine_ms << ","
              << "\"aggregate_throughput_ticks_per_second\":" << aggregate_tps << ","
              << "\"run_latency_ms_p50\":" << percentile(run_durations_ms, 0.50) << ","
              << "\"run_latency_ms_p95\":" << percentile(run_durations_ms, 0.95) << ","
              << "\"run_latency_ms_p99\":" << percentile(run_durations_ms, 0.99) << ","
              << "\"last_run_sampled_tick_latency_us_p50\":" << last_result.metrics.p50_latency_us << ","
              << "\"last_run_sampled_tick_latency_us_p95\":" << last_result.metrics.p95_latency_us << ","
              << "\"last_run_sampled_tick_latency_us_p99\":" << last_result.metrics.p99_latency_us << ","
              << "\"process_cpu_utilization_pct_of_host\":" << cpu_utilization << ","
              << "\"process_peak_rss_bytes\":" << peak_rss_bytes() << ","
              << "\"hardware\":{\"cpu_model\":\"" << cpu_model() << "\",\"logical_cores\":" << logical_cores
              << ",\"host_memory_bytes\":" << total_memory_bytes() << ",\"compiler\":\"" << __VERSION__ << "\"},"
              << "\"latency_sampling_stride_ticks\":1000}\n";
    return EXIT_SUCCESS;
}

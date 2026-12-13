#include "ColumnarTickStore.hpp"

#include <arrow/ipc/reader.h>
#include <algorithm>
#include <cmath>
#include <limits>

#if defined(__GNUC__) || defined(__clang__)
#define SWARM_PREFETCH(addr) __builtin_prefetch((addr), 0, 3)
#elif defined(_MSC_VER)
#include <xmmintrin.h>
#define SWARM_PREFETCH(addr) _mm_prefetch(reinterpret_cast<const char*>(addr), _MM_HINT_T0)
#else
#define SWARM_PREFETCH(addr) ((void)0)
#endif

namespace swarm {
namespace {

template <typename ArrayType>
std::shared_ptr<ArrayType> checked_column(
    const std::shared_ptr<arrow::RecordBatch>& batch,
    const char* name,
    const std::shared_ptr<arrow::DataType>& expected,
    std::string& error) {
    const int index = batch->schema()->GetFieldIndex(name);
    if (index < 0) {
        error = std::string("Missing required Arrow column '") + name + "'";
        return nullptr;
    }
    const auto& field = batch->schema()->field(index);
    if (!field->type()->Equals(expected)) {
        error = std::string("Arrow column '") + name + "' has incompatible type " + field->type()->ToString();
        return nullptr;
    }
    auto array = std::dynamic_pointer_cast<ArrayType>(batch->column(index));
    if (!array) {
        error = std::string("Arrow column '") + name + "' has an unsupported array representation";
        return nullptr;
    }
    if (array->null_count() != 0) {
        error = std::string("Arrow column '") + name + "' contains null values";
        return nullptr;
    }
    return array;
}

}  // namespace

ColumnarTickStore::ColumnarTickStore(const std::string& arrow_path) {
    auto maybe_file = arrow::io::MemoryMappedFile::Open(arrow_path, arrow::io::FileMode::READ);
    if (!maybe_file.ok()) {
        error_ = "Cannot open Arrow dataset: " + maybe_file.status().ToString();
        return;
    }
    mmap_file_ = *maybe_file;

    auto maybe_reader = arrow::ipc::RecordBatchFileReader::Open(mmap_file_);
    if (!maybe_reader.ok()) {
        error_ = "Cannot read Arrow IPC file: " + maybe_reader.status().ToString();
        return;
    }
    auto reader = *maybe_reader;
    int64_t previous_timestamp = std::numeric_limits<int64_t>::min();
    int64_t previous_sequence = std::numeric_limits<int64_t>::min();
    bool has_previous_timestamp = false;
    const int sequence_index = reader->schema()->GetFieldIndex("event_sequence");
    size_t offset = 0;

    for (int batch_index = 0; batch_index < reader->num_record_batches(); ++batch_index) {
        auto maybe_batch = reader->ReadRecordBatch(batch_index);
        if (!maybe_batch.ok()) {
            error_ = "Cannot read Arrow record batch " + std::to_string(batch_index) + ": " + maybe_batch.status().ToString();
            return;
        }
        auto batch = *maybe_batch;
        std::string column_error;
        auto timestamps = checked_column<arrow::Int64Array>(batch, "timestamp_ns", arrow::int64(), column_error);
        if (!timestamps) { error_ = column_error; return; }
        auto bids = checked_column<arrow::DoubleArray>(batch, "bid", arrow::float64(), column_error);
        if (!bids) { error_ = column_error; return; }
        auto asks = checked_column<arrow::DoubleArray>(batch, "ask", arrow::float64(), column_error);
        if (!asks) { error_ = column_error; return; }
        auto lasts = checked_column<arrow::DoubleArray>(batch, "last", arrow::float64(), column_error);
        if (!lasts) { error_ = column_error; return; }
        auto volumes = checked_column<arrow::Int64Array>(batch, "volume", arrow::int64(), column_error);
        if (!volumes) { error_ = column_error; return; }
        std::shared_ptr<arrow::Int64Array> sequences;
        if (sequence_index >= 0) {
            sequences = checked_column<arrow::Int64Array>(batch, "event_sequence", arrow::int64(), column_error);
            if (!sequences) { error_ = column_error; return; }
        }

        const size_t rows = static_cast<size_t>(batch->num_rows());
        for (size_t row = 0; row < rows; ++row) {
            const auto index = static_cast<int64_t>(row);
            const auto timestamp = timestamps->Value(index);
            const double bid = bids->Value(index);
            const double ask = asks->Value(index);
            const double last = lasts->Value(index);
            const auto volume = volumes->Value(index);
            const auto sequence = sequences ? sequences->Value(index) : std::numeric_limits<int64_t>::min();
            if (sequences && sequence < 0) {
                error_ = "Arrow event_sequence values must be non-negative";
                return;
            }
            if (has_previous_timestamp && timestamp < previous_timestamp) {
                error_ = "Arrow timestamps are not chronologically ordered";
                return;
            }
            if (has_previous_timestamp && timestamp == previous_timestamp &&
                (!sequences || sequence <= previous_sequence)) {
                error_ = "Duplicate Arrow timestamps require a strictly increasing event_sequence";
                return;
            }
            if (sequences && has_previous_timestamp && sequence <= previous_sequence) {
                error_ = "Arrow event_sequence values are not strictly increasing";
                return;
            }
            if (!std::isfinite(bid) || !std::isfinite(ask) || !std::isfinite(last) ||
                bid < 0.0 || ask <= 0.0 || last <= 0.0 || bid > ask || volume < 0) {
                error_ = "Arrow tick contains invalid bid/ask/last/volume values";
                return;
            }
            previous_timestamp = timestamp;
            previous_sequence = sequence;
            has_previous_timestamp = true;
        }
        if (rows == 0) {
            continue;
        }

        batches_.push_back(BatchView{
            timestamps->raw_values() + timestamps->offset(),
            bids->raw_values() + bids->offset(),
            asks->raw_values() + asks->offset(),
            lasts->raw_values() + lasts->offset(),
            volumes->raw_values() + volumes->offset(),
            rows,
            offset,
            batch,
        });
        offset += rows;
    }

    size_ = offset;
    valid_ = size_ > 0 && !batches_.empty();
    if (!valid_) {
        error_ = "Arrow dataset contains no ticks";
    }
}

bool ColumnarTickStore::locate(size_t index, size_t& batch_idx, size_t& local_idx) const {
    for (size_t b = 0; b < batches_.size(); ++b) {
        const auto& view = batches_[b];
        if (index < view.global_offset + view.rows) {
            batch_idx = b;
            local_idx = index - view.global_offset;
            return true;
        }
    }
    return false;
}

Tick ColumnarTickStore::tick_at(size_t index) const {
    size_t batch_idx = 0;
    size_t local_idx = 0;
    if (!locate(index, batch_idx, local_idx)) {
        return {};
    }
    const auto& view = batches_[batch_idx];
    return Tick{
        view.timestamps[local_idx],
        view.bids[local_idx],
        view.asks[local_idx],
        view.lasts[local_idx],
        view.volumes[local_idx],
    };
}

void ColumnarTickStore::prefetch_batch(size_t start, size_t count) const {
    if (!valid_) {
        return;
    }
    const size_t end = std::min(start + count, size_);
    for (size_t i = start; i < end; i += 64) {
        size_t batch_idx = 0;
        size_t local_idx = 0;
        if (!locate(i, batch_idx, local_idx)) {
            continue;
        }
        const auto& view = batches_[batch_idx];
        SWARM_PREFETCH(view.timestamps + local_idx);
        SWARM_PREFETCH(view.bids + local_idx);
        SWARM_PREFETCH(view.asks + local_idx);
        SWARM_PREFETCH(view.lasts + local_idx);
    }
}

}  // namespace swarm

#include "ColumnarTickStore.hpp"

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/ipc/api.h>
#include <filesystem>
#include <stdexcept>
#include <string>

#define CHECK(condition) do { if (!(condition)) throw std::runtime_error("Check failed: " #condition); } while (false)

namespace {

void write_ticks(const std::string& path, bool with_sequence) {
    std::vector<std::shared_ptr<arrow::Field>> fields = {
        arrow::field("timestamp_ns", arrow::int64()),
        arrow::field("bid", arrow::float64()),
        arrow::field("ask", arrow::float64()),
        arrow::field("last", arrow::float64()),
        arrow::field("volume", arrow::int64()),
    };
    if (with_sequence) fields.push_back(arrow::field("event_sequence", arrow::int64()));
    auto schema = arrow::schema(fields);
    arrow::Int64Builder ts_builder;
    CHECK(ts_builder.Append(1).ok());
    CHECK(ts_builder.Append(1).ok());
    std::shared_ptr<arrow::Array> ts;
    CHECK(ts_builder.Finish(&ts).ok());

    auto doubles = [](double value) {
        arrow::DoubleBuilder builder;
        CHECK(builder.Append(value).ok());
        CHECK(builder.Append(value).ok());
        std::shared_ptr<arrow::Array> result;
        CHECK(builder.Finish(&result).ok());
        return result;
    };
    auto ints = [](int64_t value) {
        arrow::Int64Builder builder;
        CHECK(builder.Append(value).ok());
        CHECK(builder.Append(value).ok());
        std::shared_ptr<arrow::Array> result;
        CHECK(builder.Finish(&result).ok());
        return result;
    };
    std::vector<std::shared_ptr<arrow::Array>> columns = {
        ts, doubles(99.0), doubles(101.0), doubles(100.0), ints(10),
    };
    if (with_sequence) {
        arrow::Int64Builder seq_builder;
        CHECK(seq_builder.Append(0).ok());
        CHECK(seq_builder.Append(1).ok());
        std::shared_ptr<arrow::Array> seq;
        CHECK(seq_builder.Finish(&seq).ok());
        columns.push_back(seq);
    }
    auto batch = arrow::RecordBatch::Make(schema, 2, columns);
    auto output_result = arrow::io::FileOutputStream::Open(path);
    CHECK(output_result.ok());
    auto output = *output_result;
    auto writer_result = arrow::ipc::MakeFileWriter(output, schema);
    CHECK(writer_result.ok());
    auto writer = *writer_result;
    CHECK(writer->WriteRecordBatch(*batch).ok());
    CHECK(writer->Close().ok());
    CHECK(output->Close().ok());
}

}  // namespace

int main(int argc, char** argv) {
    const auto root = std::filesystem::temp_directory_path();
    const auto valid_path = (root / "hypertick_duplicate_times_sequence.arrow").string();
    const auto invalid_path = (root / "hypertick_duplicate_times_no_sequence.arrow").string();
    write_ticks(valid_path, true);
    write_ticks(invalid_path, false);

    swarm::ColumnarTickStore valid(valid_path);
    CHECK(valid.valid());
    CHECK(valid.size() == 2);
    CHECK(valid.tick_at(0).timestamp_ns == valid.tick_at(1).timestamp_ns);

    swarm::ColumnarTickStore invalid(invalid_path);
    CHECK(!invalid.valid());
    CHECK(invalid.error().find("event_sequence") != std::string::npos);

    if (argc > 1) {
        swarm::ColumnarTickStore generated(argv[1]);
        CHECK(generated.valid());
        CHECK(generated.size() > 0);
    }
    std::filesystem::remove(valid_path);
    std::filesystem::remove(invalid_path);
}

#include "ArrowTickReader.hpp"

#include "ColumnarTickStore.hpp"

namespace swarm {

ArrowTickReader::ArrowTickReader(const std::string& arrow_path) {
    ColumnarTickStore store(arrow_path);
    if (!store.valid()) {
        return;
    }
    ticks_.reserve(store.size());
    for (size_t index = 0; index < store.size(); ++index) {
        ticks_.push_back(store.tick_at(index));
    }
    valid_ = !ticks_.empty();
}

}  // namespace swarm

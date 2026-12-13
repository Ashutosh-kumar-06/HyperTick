cmake_minimum_required(VERSION 3.20)
project(trading_swarm_worker LANGUAGES CXX)

include(CTest)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

option(SWARM_ENABLE_AVX2 "Enable AVX2 SIMD optimizations" ON)

if(SWARM_ENABLE_AVX2)
    include(CheckCXXCompilerFlag)
    check_cxx_compiler_flag("-mavx2" COMPILER_SUPPORTS_AVX2)
    if(COMPILER_SUPPORTS_AVX2)
        add_compile_options(-mavx2 -mfma)
        add_compile_definitions(SWARM_AVX2=1)
    endif()
endif()

find_package(Arrow REQUIRED)

add_library(swarm_core STATIC
    src/ColumnarTickStore.cpp
    src/ArrowTickReader.cpp
    src/OrderMatchingSimulator.cpp
    src/BacktestEngine.cpp
)

target_include_directories(swarm_core PUBLIC include)
target_link_libraries(swarm_core PUBLIC Arrow::arrow_shared)

add_executable(swarm_worker src/main.cpp)
target_link_libraries(swarm_worker PRIVATE swarm_core dl)

add_executable(swarm_benchmark src/benchmark_main.cpp)
target_link_libraries(swarm_benchmark PRIVATE swarm_core)

add_library(example_bollinger SHARED strategies/example_bollinger.cpp)
target_include_directories(example_bollinger PRIVATE include)
set_target_properties(example_bollinger PROPERTIES
    OUTPUT_NAME "example_bollinger"
    PREFIX ""
)

if(BUILD_TESTING)
    add_executable(test_order_matching tests/test_order_matching.cpp)
    target_link_libraries(test_order_matching PRIVATE swarm_core)
    add_test(NAME order_matching COMMAND test_order_matching)

    add_executable(test_metrics tests/test_metrics.cpp)
    target_link_libraries(test_metrics PRIVATE swarm_core)
    add_test(NAME metrics COMMAND test_metrics)

    add_executable(test_columnar_tick_store tests/test_columnar_tick_store.cpp)
    target_link_libraries(test_columnar_tick_store PRIVATE swarm_core)
    add_test(NAME columnar_tick_store COMMAND test_columnar_tick_store)
endif()

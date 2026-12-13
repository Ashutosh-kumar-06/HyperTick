#include "OrderMatchingSimulator.hpp"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

void expect(bool condition, const std::string& message) {
    if (!condition) {
        throw std::runtime_error(message);
    }
}

void near(double actual, double expected, const std::string& message) {
    expect(std::abs(actual - expected) < 1e-9, message);
}

swarm::Tick tick(double bid, double ask, double last, int64_t volume, int64_t ts = 100) {
    return swarm::Tick{ts, bid, ask, last, volume};
}

swarm::SignalEvent signal(
    swarm::Side side,
    double quantity,
    swarm::OrderType type = swarm::OrderType::Market,
    double limit = 0.0,
    uint64_t id = 0,
    int64_t expires = 0,
    swarm::SignalAction action = swarm::SignalAction::Submit) {
    return swarm::SignalEvent{side, quantity, limit, type, id, expires, action};
}

void test_market_buy_and_sell() {
    swarm::OrderMatchingSimulator oms(0.0, 0.0, 1'000.0, 1.0, 100.0);
    auto buys = oms.process_signals({signal(swarm::Side::Buy, 10)}, tick(9.0, 10.0, 9.5, 100), 100);
    expect(buys.size() == 1, "market buy fills");
    near(buys[0].fill_price, 10.0, "market buy crosses ask");
    near(oms.cash(), 900.0, "cash after market buy");
    near(oms.position(), 10.0, "position after market buy");

    auto sells = oms.process_signals({signal(swarm::Side::Sell, 10)}, tick(12.0, 13.0, 12.5, 100, 200), 200);
    expect(sells.size() == 1, "market sell fills");
    near(sells[0].fill_price, 12.0, "market sell crosses bid");
    near(oms.cash(), 1'020.0, "cash after market sell");
    near(oms.position(), 0.0, "position after market sell");
}

void test_limit_bounds_slippage() {
    swarm::OrderMatchingSimulator buy_oms(0.0, 200.0, 10'000.0, 1.0, 100.0);
    auto buy = buy_oms.process_signals(
        {signal(swarm::Side::Buy, 1, swarm::OrderType::Limit, 101.0)}, tick(99.0, 100.0, 99.5, 10), 100);
    expect(buy.size() == 1, "marketable buy limit fills");
    expect(buy[0].fill_price <= 101.0, "buy slippage cannot exceed limit");

    swarm::OrderMatchingSimulator sell_oms(0.0, 200.0, 10'000.0, 1.0, 100.0);
    sell_oms.process_signals({signal(swarm::Side::Buy, 1)}, tick(99.0, 100.0, 99.5, 10), 100);
    auto sell = sell_oms.process_signals(
        {signal(swarm::Side::Sell, 1, swarm::OrderType::Limit, 99.0)}, tick(100.0, 101.0, 100.5, 10, 200), 200);
    expect(sell.size() == 1, "marketable sell limit fills");
    expect(sell[0].fill_price >= 99.0, "sell slippage cannot fall below limit");
}

void test_partial_fill_and_liquidity_cap() {
    swarm::OrderMatchingSimulator market(0.0, 0.0, 1'000.0, 0.1, 100.0);
    auto fills = market.process_signals({signal(swarm::Side::Buy, 4)}, tick(9.0, 10.0, 9.5, 10), 100);
    expect(fills.size() == 1, "market order partially fills");
    near(fills[0].quantity, 1.0, "tick volume participation caps fill");
    near(market.position(), 1.0, "partial market order updates position");
    expect(market.order_updates().back().status == swarm::OrderStatus::Canceled, "market remainder is canceled");

    swarm::OrderMatchingSimulator limit(0.0, 0.0, 1'000.0, 0.1, 100.0);
    auto first = limit.process_signals(
        {signal(swarm::Side::Buy, 2, swarm::OrderType::Limit, 10.0)}, tick(9.0, 10.0, 9.5, 10), 100);
    expect(first.size() == 1, "limit order partially fills");
    near(first[0].quantity, 1.0, "first partial fill respects liquidity");
    auto second = limit.process_signals({}, tick(9.0, 10.0, 9.5, 10, 200), 200);
    expect(second.size() == 1, "limit order remainder fills on next tick");
    near(limit.position(), 2.0, "limit remainder updates position");
}

void test_orders_use_arrival_fifo_when_liquidity_is_limited() {
    swarm::OrderMatchingSimulator oms(0.0, 0.0, 1'000.0, 1.0, 100.0);
    const auto fills = oms.process_signals(
        {signal(swarm::Side::Buy, 1, swarm::OrderType::Market, 0.0, 101),
         signal(swarm::Side::Buy, 1, swarm::OrderType::Market, 0.0, 102)},
        tick(9.0, 10.0, 9.5, 1),
        100);
    expect(fills.size() == 1 && fills[0].order_id == 101, "arrival order consumes simplified tick liquidity first");
}

void test_cancel_expiry_invalid_and_duplicate_orders() {
    swarm::OrderMatchingSimulator oms(0.0, 0.0, 1'000.0, 1.0, 100.0);
    oms.process_signals(
        {signal(swarm::Side::Buy, 1, swarm::OrderType::Limit, 9.0, 42)}, tick(9.5, 10.0, 9.8, 10), 100);
    oms.process_signals(
        {signal(swarm::Side::Buy, 0, swarm::OrderType::Limit, 9.0, 42, 0, swarm::SignalAction::Cancel)},
        tick(9.5, 10.0, 9.8, 10, 150), 150);
    expect(oms.order_updates().back().status == swarm::OrderStatus::Canceled, "pending limit order can be canceled");

    oms.process_signals(
        {signal(swarm::Side::Buy, 1, swarm::OrderType::Limit, 9.0, 43, 200)}, tick(9.5, 10.0, 9.8, 10, 150), 150);
    oms.process_signals({}, tick(9.5, 10.0, 9.8, 10, 200), 200);
    expect(oms.order_updates().back().status == swarm::OrderStatus::Expired, "limit order expires at its deadline");

    oms.process_signals(
        {signal(swarm::Side::Buy, 1, swarm::OrderType::Limit, 0.0, 44)}, tick(9.5, 10.0, 9.8, 10, 250), 250);
    expect(oms.order_updates().back().status == swarm::OrderStatus::Rejected, "invalid limit price is rejected");

    auto duplicate = oms.process_signals(
        {signal(swarm::Side::Buy, 1, swarm::OrderType::Market, 0.0, 45),
         signal(swarm::Side::Buy, 1, swarm::OrderType::Market, 0.0, 45)},
        tick(9.5, 10.0, 9.8, 10, 300), 300);
    expect(duplicate.size() == 1, "duplicate order ID executes no more than once");
    expect(std::any_of(oms.order_updates().begin(), oms.order_updates().end(), [](const auto& update) {
        return update.status == swarm::OrderStatus::Rejected;
    }), "duplicate order ID is rejected");
}

void test_buying_power_and_position_limit() {
    swarm::OrderMatchingSimulator low_cash(0.0, 0.0, 50.0, 1.0, 100.0);
    auto fills = low_cash.process_signals({signal(swarm::Side::Buy, 10)}, tick(9.0, 10.0, 9.5, 100), 100);
    expect(fills.size() == 1, "affordable portion fills");
    near(fills[0].quantity, 5.0, "buy fills only within available cash");
    near(low_cash.cash(), 0.0, "buying power does not go negative");

    swarm::OrderMatchingSimulator capped(0.0, 0.0, 1'000.0, 1.0, 5.0);
    auto capped_fill = capped.process_signals({signal(swarm::Side::Buy, 10)}, tick(9.0, 10.0, 9.5, 100), 100);
    expect(capped_fill.size() == 1, "position capacity fills partially");
    near(capped.position(), 5.0, "position limit is enforced");
}

void test_realized_pnl_includes_both_commissions() {
    swarm::OrderMatchingSimulator oms(100.0, 0.0, 1'000.0, 1.0, 100.0);
    oms.process_signals({signal(swarm::Side::Buy, 5)}, tick(9.0, 10.0, 9.5, 10), 100);
    oms.process_signals({signal(swarm::Side::Sell, 5)}, tick(12.0, 13.0, 12.5, 10, 200), 200);
    near(oms.realized_pnl(), 8.9, "realized P&L includes entry and exit commissions");
    near(oms.cash(), 1'008.9, "cash and realized P&L reconcile for a closed trade");
    expect(oms.completed_trade_pnls().size() == 1, "closed trade P&L is recorded once");
    near(oms.completed_trade_pnls().front(), 8.9, "closed trade P&L includes both commissions");
}

}  // namespace

int main() {
    try {
        test_market_buy_and_sell();
        test_limit_bounds_slippage();
        test_partial_fill_and_liquidity_cap();
        test_orders_use_arrival_fifo_when_liquidity_is_limited();
        test_cancel_expiry_invalid_and_duplicate_orders();
        test_buying_power_and_position_limit();
        test_realized_pnl_includes_both_commissions();
    } catch (const std::exception& exc) {
        std::cerr << "order matching test failed: " << exc.what() << '\n';
        return EXIT_FAILURE;
    }
    std::cout << "order matching tests passed\n";
    return EXIT_SUCCESS;
}

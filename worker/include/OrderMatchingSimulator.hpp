#pragma once

#include "StrategyInterface.hpp"

#include <deque>
#include <unordered_set>
#include <vector>

namespace swarm {

struct PendingOrder {
    uint64_t order_id;
    Side side;
    double remaining_quantity;
    double limit_price;
    OrderType order_type;
    int64_t expires_at_ns;
};

/// Simplified FIFO execution model using a configured fraction of reported tick volume.
class OrderMatchingSimulator {
public:
    OrderMatchingSimulator(
        double commission_bps,
        double slippage_bps,
        double initial_capital = 100'000.0,
        double liquidity_participation_rate = 0.1,
        double max_position_qty = 10'000.0);

    std::vector<FillEvent> process_signals(
        const std::vector<SignalEvent>& signals,
        const Tick& tick,
        int64_t timestamp_ns);

    double position() const { return position_; }
    double cash() const { return cash_; }
    double realized_pnl() const { return realized_pnl_; }
    uint64_t completed_trades() const { return completed_trades_; }
    double equity(double mark_price) const { return cash_ + position_ * mark_price; }

    const std::vector<double>& equity_curve() const { return equity_curve_; }
    const std::vector<double>& completed_trade_pnls() const { return completed_trade_pnls_; }
    const std::vector<OrderUpdateEvent>& order_updates() const { return order_updates_; }

private:
    double apply_slippage(Side side, double price) const;
    double commission_for(double notional) const;
    void update_order(uint64_t order_id, OrderStatus status, double remaining, int64_t timestamp_ns, std::string reason = "");

    double commission_bps_;
    double slippage_bps_;
    double liquidity_participation_rate_;
    double max_position_qty_;
    double position_{0.0};
    double cash_{0.0};
    double average_cost_{0.0};
    double realized_pnl_{0.0};
    double current_trade_pnl_{0.0};
    uint64_t completed_trades_{0};
    std::deque<PendingOrder> book_;
    std::vector<double> equity_curve_;
    std::vector<double> completed_trade_pnls_;
    std::vector<OrderUpdateEvent> order_updates_;
    std::unordered_set<uint64_t> seen_order_ids_;
    uint64_t next_order_id_{1};
};

}  // namespace swarm

#include "OrderMatchingSimulator.hpp"

#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <utility>

namespace swarm {

OrderMatchingSimulator::OrderMatchingSimulator(
    double commission_bps,
    double slippage_bps,
    double initial_capital,
    double liquidity_participation_rate,
    double max_position_qty)
    : commission_bps_(commission_bps),
      slippage_bps_(slippage_bps),
      liquidity_participation_rate_(liquidity_participation_rate),
      max_position_qty_(max_position_qty),
      cash_(initial_capital) {
    if (!std::isfinite(commission_bps_) || commission_bps_ < 0.0 ||
        !std::isfinite(slippage_bps_) || slippage_bps_ < 0.0 ||
        !std::isfinite(initial_capital) || initial_capital <= 0.0 ||
        !std::isfinite(liquidity_participation_rate_) ||
        liquidity_participation_rate_ < 0.0 || liquidity_participation_rate_ > 1.0 ||
        !std::isfinite(max_position_qty_) || max_position_qty_ < 0.0) {
        throw std::invalid_argument("Invalid order simulator configuration");
    }
    equity_curve_.push_back(initial_capital);
}

double OrderMatchingSimulator::apply_slippage(Side side, double price) const {
    const double factor = slippage_bps_ / 10'000.0;
    return side == Side::Buy ? price * (1.0 + factor) : price * (1.0 - factor);
}

double OrderMatchingSimulator::commission_for(double notional) const {
    return std::abs(notional) * (commission_bps_ / 10'000.0);
}

void OrderMatchingSimulator::update_order(
    uint64_t order_id,
    OrderStatus status,
    double remaining,
    int64_t timestamp_ns,
    std::string reason) {
    order_updates_.push_back(OrderUpdateEvent{order_id, status, remaining, timestamp_ns, std::move(reason)});
}

std::vector<FillEvent> OrderMatchingSimulator::process_signals(
    const std::vector<SignalEvent>& signals,
    const Tick& tick,
    int64_t timestamp_ns) {
    std::vector<FillEvent> fills;
    order_updates_.clear();

    for (const auto& signal : signals) {
        if (signal.action == SignalAction::Cancel) {
            const auto pending = std::find_if(book_.begin(), book_.end(), [&](const PendingOrder& order) {
                return order.order_id == signal.order_id;
            });
            if (pending == book_.end()) {
                update_order(signal.order_id, OrderStatus::Rejected, 0.0, timestamp_ns, "Order is not pending");
            } else {
                update_order(pending->order_id, OrderStatus::Canceled, pending->remaining_quantity, timestamp_ns);
                book_.erase(pending);
            }
            continue;
        }
        if (signal.action != SignalAction::Submit) {
            update_order(signal.order_id, OrderStatus::Rejected, signal.quantity, timestamp_ns, "Unsupported order action");
            continue;
        }

        uint64_t id = signal.order_id;
        if (id == 0) {
            while (seen_order_ids_.contains(next_order_id_)) {
                ++next_order_id_;
            }
            id = next_order_id_++;
        }
        if (!seen_order_ids_.insert(id).second) {
            update_order(id, OrderStatus::Rejected, signal.quantity, timestamp_ns, "Duplicate order ID");
            continue;
        }
        if (!std::isfinite(signal.quantity) || signal.quantity <= 0.0) {
            update_order(id, OrderStatus::Rejected, signal.quantity, timestamp_ns, "Quantity must be finite and positive");
            continue;
        }
        if (signal.order_type != OrderType::Market && signal.order_type != OrderType::Limit) {
            update_order(id, OrderStatus::Rejected, signal.quantity, timestamp_ns, "Unsupported order type");
            continue;
        }
        if (signal.side != Side::Buy && signal.side != Side::Sell) {
            update_order(id, OrderStatus::Rejected, signal.quantity, timestamp_ns, "Unsupported order side");
            continue;
        }
        if (signal.order_type == OrderType::Limit &&
            (!std::isfinite(signal.limit_price) || signal.limit_price <= 0.0)) {
            update_order(id, OrderStatus::Rejected, signal.quantity, timestamp_ns, "Limit price must be finite and positive");
            continue;
        }
        if (signal.expires_at_ns > 0 && signal.expires_at_ns <= timestamp_ns) {
            update_order(id, OrderStatus::Expired, signal.quantity, timestamp_ns, "Order expired before matching");
            continue;
        }

        book_.push_back(PendingOrder{
            id,
            signal.side,
            signal.quantity,
            signal.limit_price,
            signal.order_type,
            signal.expires_at_ns,
        });
        update_order(id, OrderStatus::Accepted, signal.quantity, timestamp_ns);
    }

    double available_liquidity = static_cast<double>(std::max<int64_t>(0, tick.volume)) * liquidity_participation_rate_;
    std::deque<PendingOrder> remaining_orders;
    for (auto order : book_) {
        if (order.expires_at_ns > 0 && timestamp_ns >= order.expires_at_ns) {
            update_order(order.order_id, OrderStatus::Expired, order.remaining_quantity, timestamp_ns, "Order time-in-force expired");
            continue;
        }

        double reference_price = order.side == Side::Buy ? tick.ask : tick.bid;
        if (!std::isfinite(reference_price) || reference_price <= 0.0) {
            reference_price = tick.last;
        }
        if (!std::isfinite(reference_price) || reference_price <= 0.0) {
            if (order.order_type == OrderType::Market) {
                update_order(order.order_id, OrderStatus::Canceled, order.remaining_quantity, timestamp_ns, "No valid market price");
            } else {
                remaining_orders.push_back(order);
            }
            continue;
        }

        if (order.order_type == OrderType::Limit) {
            const bool marketable =
                (order.side == Side::Buy && reference_price <= order.limit_price) ||
                (order.side == Side::Sell && reference_price >= order.limit_price);
            if (!marketable) {
                remaining_orders.push_back(order);
                continue;
            }
        }

        double fill_price = apply_slippage(order.side, reference_price);
        if (order.order_type == OrderType::Limit) {
            fill_price = order.side == Side::Buy
                ? std::min(fill_price, order.limit_price)
                : std::max(fill_price, order.limit_price);
        }
        if (!std::isfinite(fill_price) || fill_price <= 0.0) {
            if (order.order_type == OrderType::Market) {
                update_order(order.order_id, OrderStatus::Canceled, order.remaining_quantity, timestamp_ns, "Invalid execution price");
            } else {
                remaining_orders.push_back(order);
            }
            continue;
        }

        double fill_quantity = std::min(order.remaining_quantity, available_liquidity);
        bool position_limited = false;
        bool buying_power_limited = false;
        if (order.side == Side::Buy) {
            const double position_capacity = std::max(0.0, max_position_qty_ - position_);
            const double commission_rate = commission_bps_ / 10'000.0;
            const double affordable_quantity = cash_ / (fill_price * (1.0 + commission_rate));
            position_limited = position_capacity <= 1e-12;
            buying_power_limited = affordable_quantity <= 1e-12;
            fill_quantity = std::min({fill_quantity, position_capacity, std::max(0.0, affordable_quantity)});
        } else {
            // The simulator is long-only: sells cannot create an uncollateralized short.
            position_limited = position_ <= 1e-12;
            fill_quantity = std::min(fill_quantity, std::max(0.0, position_));
        }

        if (fill_quantity > 0.0) {
            const double notional = fill_price * fill_quantity;
            const double commission = commission_for(notional);
            if (order.side == Side::Buy) {
                const double new_position = position_ + fill_quantity;
                average_cost_ = ((average_cost_ * position_) + notional + commission) / new_position;
                cash_ -= notional + commission;
                position_ = new_position;
            } else {
                const double trade_pnl = (fill_price - average_cost_) * fill_quantity - commission;
                realized_pnl_ += trade_pnl;
                current_trade_pnl_ += trade_pnl;
                cash_ += notional - commission;
                const bool closes_position = fill_quantity >= position_ - 1e-12;
                position_ -= fill_quantity;
                if (position_ <= 1e-12) {
                    position_ = 0.0;
                    average_cost_ = 0.0;
                    if (closes_position) {
                        ++completed_trades_;
                        completed_trade_pnls_.push_back(current_trade_pnl_);
                        current_trade_pnl_ = 0.0;
                    }
                }
            }

            available_liquidity = std::max(0.0, available_liquidity - fill_quantity);
            fills.push_back(FillEvent{order.side, fill_quantity, fill_price, commission, timestamp_ns, order.order_id});
            order.remaining_quantity -= fill_quantity;
            if (order.remaining_quantity <= 1e-12) {
                order.remaining_quantity = 0.0;
                update_order(order.order_id, OrderStatus::Filled, 0.0, timestamp_ns);
                continue;
            }
            update_order(order.order_id, OrderStatus::PartiallyFilled, order.remaining_quantity, timestamp_ns);
        }

        if (order.side == Side::Buy) {
            position_limited = position_limited || max_position_qty_ - position_ <= 1e-12;
            buying_power_limited = buying_power_limited || cash_ <= 1e-12;
        } else {
            position_limited = position_limited || position_ <= 1e-12;
        }

        if (order.order_type == OrderType::Market) {
            const char* reason = available_liquidity <= 1e-12
                ? "Remaining quantity exceeds tick liquidity"
                : (order.side == Side::Buy && position_ >= max_position_qty_
                    ? "Position limit reached"
                    : (order.side == Side::Buy && cash_ <= 0.0 ? "Insufficient buying power" : "Insufficient position"));
            update_order(order.order_id, OrderStatus::Canceled, order.remaining_quantity, timestamp_ns, reason);
        } else if (position_limited || buying_power_limited) {
            update_order(
                order.order_id,
                OrderStatus::Rejected,
                order.remaining_quantity,
                timestamp_ns,
                position_limited ? "Position limit or available position reached" : "Insufficient buying power");
        } else {
            remaining_orders.push_back(order);
        }
    }

    book_ = std::move(remaining_orders);
    const double mark = tick.last > 0 ? tick.last : (tick.bid + tick.ask) / 2.0;
    if (std::isfinite(mark) && mark > 0.0) {
        equity_curve_.push_back(equity(mark));
    }
    return fills;
}

}  // namespace swarm

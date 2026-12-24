#pragma once

#include <concepts>
#include <cstdint>
#include <limits>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <variant>

namespace wallet {

using Cents = std::int64_t;
enum class Currency { USD };
enum class OrderStatus { Created, Paid, Canceled, Issued };
enum class TopupStatus { Pending, Succeeded, Failed };
enum class LedgerKind { Topup, Purchase, Refund };

template<std::integral T>
    requires (!std::same_as<T, bool>)
constexpr Cents checkedCents(T value) {
    if (!std::in_range<Cents>(value)) {
        throw std::out_of_range("cents exceed BIGINT");
    }
    return static_cast<Cents>(value);
}

class Amount {
public:
    template<std::integral T>
    explicit constexpr Amount(T cents) : cents_(checkedCents(cents)) {
        if (cents_ <= 0) {
            throw std::invalid_argument("amount must be positive");
        }
    }

    constexpr Cents cents() const { return cents_; }

private:
    Cents cents_;
};

class Balance {
public:
    constexpr Balance() = default;

    template<std::integral T>
    explicit constexpr Balance(T cents) : cents_(checkedCents(cents)) {
        if (cents_ < 0) {
            throw std::invalid_argument("negative balance");
        }
    }

    constexpr Cents cents() const { return cents_; }

    constexpr Balance plus(Amount amount) const {
        if (amount.cents() > std::numeric_limits<Cents>::max() - cents_) {
            throw std::overflow_error("balance overflow");
        }
        return Balance{cents_ + amount.cents()};
    }

    constexpr Balance minus(Amount amount) const {
        if (amount.cents() > cents_) {
            throw std::domain_error("insufficient funds");
        }
        return Balance{cents_ - amount.cents()};
    }

private:
    Cents cents_ = 0;
};

using UserId = std::int64_t;
struct OrderId { std::int64_t value; };
struct TopupId { std::string uuid; };

struct Wallet {
    UserId userId;
    Balance balance;
    static constexpr Currency currency = Currency::USD;
};

struct Order {
    OrderId id;
    UserId userId;
    const Amount price;
    OrderStatus status = OrderStatus::Created;
};

struct Topup {
    TopupId id;
    UserId userId;
    const Amount amount;
    std::string requestKey;
    std::optional<std::string> providerSessionId;
    TopupStatus status = TopupStatus::Pending;
    static constexpr Currency currency = Currency::USD;
};

struct Purchase { OrderId orderId; };
struct Refund { OrderId orderId; };

struct LedgerEntry {
    UserId userId;
    std::variant<TopupId, Purchase, Refund> source;
    Amount amount;

    LedgerKind kind() const {
        if (std::holds_alternative<TopupId>(source)) {
            return LedgerKind::Topup;
        }
        return std::holds_alternative<Purchase>(source) ? LedgerKind::Purchase : LedgerKind::Refund;
    }

    Cents deltaCents() const {
        return kind() == LedgerKind::Purchase ? -amount.cents() : amount.cents();
    }
};

} // namespace wallet

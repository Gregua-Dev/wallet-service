#pragma once

#include "domain/wallet.hpp"
#include <pqxx/pqxx>

namespace wallet {
enum class Action { Pay, Cancel };

struct Outcome {
    const char *code;
    std::string status;
    Balance balance;
    bool conflict = false;
};

class WalletService {
public:
    static std::optional<std::string> snapshot(pqxx::connection &db, UserId user, bool exactMoney = false, bool stringIds = false);
};

class OrderService {
public:
    static std::optional<Outcome> execute(pqxx::connection &db, UserId user,
                                          OrderId order, Action action);
};
} // namespace wallet

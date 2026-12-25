#include "services.hpp"

namespace wallet {

std::optional<std::string> WalletService::snapshot(pqxx::connection &db, UserId user, bool exactMoney, bool stringIds) {
    pqxx::read_transaction tx{db};
    auto rows = tx.exec_params(R"sql(
        SELECT json_build_object(
            'code', 'OK', 'balance_cents', CASE WHEN $2::boolean THEN to_json(balance_cents::text) ELSE to_json(balance_cents) END, 'currency', currency,
            'orders', COALESCE((
                SELECT json_agg(json_build_object(
                    'id', CASE WHEN $3::boolean THEN to_json(id::text) ELSE to_json(id) END,
                    'amount_cents', CASE WHEN $2::boolean THEN to_json(amount_cents::text) ELSE to_json(amount_cents) END,
                    'status', status) ORDER BY id)
                FROM orders WHERE user_id = w.user_id), '[]'),
            'topups', COALESCE((
                SELECT json_agg(json_build_object('id', id, 'amount_cents', CASE WHEN $2::boolean THEN to_json(amount_cents::text) ELSE to_json(amount_cents) END,
                    'status', status, 'currency', currency, 'created_at', created_at)
                    ORDER BY created_at DESC NULLS LAST, id DESC)
                FROM topups WHERE user_id = w.user_id), '[]'),
            'ledger', COALESCE((
                SELECT json_agg(json_build_object(
                    'id', CASE WHEN $3::boolean THEN to_json(id::text) ELSE to_json(id) END,
                    'kind', kind,
                    'delta_cents', CASE WHEN $2::boolean THEN to_json(delta_cents::text) ELSE to_json(delta_cents) END,
                    'order_id', CASE WHEN $3::boolean THEN to_json(order_id::text) ELSE to_json(order_id) END,
                    'topup_id', topup_id, 'created_at', created_at)
                    ORDER BY created_at DESC, id DESC)
                FROM ledger_entries WHERE user_id = w.user_id), '[]')
        ) FROM wallets w WHERE user_id = $1
    )sql", user, exactMoney, stringIds);
    tx.commit();
    if (rows.empty()) {
        return std::nullopt;
    }
    return rows[0][0].as<std::string>();
}

namespace {
Outcome apply(pqxx::work &tx, UserId user, OrderId id, Balance balance,
              const std::string &status, Amount price, Action action) {
    const bool pay = action == Action::Pay;
    if (pay) {
        if (status == "PAID" || status == "ISSUED") {
            return {"ALREADY_PAID", status, balance};
        }
        if (status == "CANCELED") {
            return {"ORDER_CANCELED", status, balance, true};
        }
        if (status != "CREATED") {
            throw std::logic_error("unexpected order status");
        }
        if (balance.cents() < price.cents()) {
            return {"INSUFFICIENT_FUNDS", status, balance, true};
        }
    } else {
        if (status == "CANCELED") {
            return {"ALREADY_CANCELED", status, balance};
        }
        if (status == "CREATED") {
            return {"ORDER_NOT_PAID", status, balance, true};
        }
        if (status == "ISSUED") {
            return {"ORDER_ALREADY_ISSUED", status, balance, true};
        }
        if (status != "PAID") {
            throw std::logic_error("unexpected order status");
        }
        // The composite FK also guarantees that the purchase equals the fixed price.
        auto purchase = tx.exec_params1(
            "SELECT amount_cents FROM ledger_entries "
            "WHERE user_id=$1 AND order_id=$2 AND kind='PURCHASE'", user, id.value);
        if (purchase[0].as<Cents>() != price.cents()) {
            throw std::logic_error("inconsistent purchase");
        }
    }

    auto next = pay ? balance.minus(price) : balance.plus(price);
    const std::string nextStatus = pay ? "PAID" : "CANCELED";
    tx.exec_params1("UPDATE wallets SET balance_cents=$1 WHERE user_id=$2 RETURNING user_id",
                    next.cents(), user);
    tx.exec_params1("UPDATE orders SET status=$1 WHERE id=$2 AND user_id=$3 RETURNING id",
                    nextStatus, id.value, user);
    // now() would timestamp a waiting refund before the purchase it follows.
    tx.exec_params0("INSERT INTO ledger_entries(user_id, kind, delta_cents, order_id, created_at) "
                    "VALUES ($1, $2, $3, $4, clock_timestamp())", user, pay ? "PURCHASE" : "REFUND",
                    pay ? -price.cents() : price.cents(), id.value);
    return {pay ? "PAID" : "CANCELED", nextStatus, next};
}
} // namespace

std::optional<Outcome> OrderService::execute(pqxx::connection &db, UserId user,
                                              OrderId id, Action action) {
    pqxx::work tx{db};
    tx.exec0("SET TRANSACTION ISOLATION LEVEL READ COMMITTED");
    auto owner = tx.exec_params("SELECT user_id FROM orders WHERE id=$1 AND user_id=$2",
                                id.value, user);
    if (owner.empty()) {
        tx.commit();
        return std::nullopt;
    }

    auto funds = tx.exec_params1("SELECT balance_cents FROM wallets WHERE user_id=$1 FOR UPDATE", user);
    auto order = tx.exec_params1(
        "SELECT status, amount_cents FROM orders WHERE id=$1 AND user_id=$2 FOR UPDATE",
        id.value, user);
    auto result = apply(tx, user, id, Balance{funds[0].as<Cents>()},
                        order[0].as<std::string>(), Amount{order[1].as<Cents>()}, action);
    tx.commit();
    return result;
}
} // namespace wallet

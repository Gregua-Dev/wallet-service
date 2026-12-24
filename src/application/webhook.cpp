#include "webhook.hpp"
#include <json/json.h>
#include <openssl/hmac.h>
#include <openssl/crypto.h>
#include <charconv>
#include <ctime>
#include <regex>

namespace wallet {
bool verifySignature(std::string_view header, std::string_view body, const std::string &secret) {
    auto split = header.find(",v1=");
    if (secret.empty() || !header.starts_with("t=") || split == header.npos ||
        split <= 2 || header.size() != split + 68) return false;
    auto timestamp = header.substr(2, split - 2);
    std::int64_t seconds{};
    auto end = timestamp.data() + timestamp.size();
    auto parsed = std::from_chars(timestamp.data(), end, seconds);
    auto now = std::time(nullptr);
    if (parsed.ec != std::errc{} || parsed.ptr != end || seconds < now - 300 || seconds > now + 300)
        return false;

    std::string message(timestamp);
    message += '.';
    message += body;
    unsigned char mac[32];
    if (!HMAC(EVP_sha256(), secret.data(), secret.size(),
              reinterpret_cast<const unsigned char *>(message.data()), message.size(), mac, nullptr))
        return false;
    constexpr char hex[] = "0123456789abcdef";
    char expected[64];
    for (unsigned i = 0; i < sizeof(mac); ++i) {
        expected[2*i] = hex[mac[i] >> 4];
        expected[2*i+1] = hex[mac[i] & 15];
    }
    return CRYPTO_memcmp(expected, header.data() + split + 4, sizeof(expected)) == 0;
}

std::optional<StripeEvent> parseEvent(std::string_view body) {
    Json::CharReaderBuilder builder;
    builder["rejectDupKeys"] = true;
    builder["failIfExtra"] = true;
    builder["allowComments"] = false;
    builder["allowTrailingCommas"] = false;
    builder["stackLimit"] = 32;
    std::unique_ptr<Json::CharReader> reader(builder.newCharReader());
    Json::Value root;
    std::string errors;
    try {
        if (!reader->parse(body.data(), body.data()+body.size(), &root, &errors)) return {};
    } catch (const Json::Exception &) {
        return {};
    }
    if (!root.isObject() || !root["data"].isObject() || !root["data"]["object"].isObject()
        || !root["id"].isString() || !root["type"].isString()) return {};
    const auto &obj = root["data"]["object"];
    if (!obj["id"].isString() || obj["amount_total"].type() != Json::intValue
        || !obj["amount_total"].isInt() || obj["amount_total"].asInt() <= 0
        || obj["currency"] != "usd") return {};
    auto id = root["id"].asString();
    auto session = obj["id"].asString();
    static const std::regex eventId("evt_[a-zA-Z0-9_-]{1,200}");
    static const std::regex sessionId("cs_[a-zA-Z0-9_-]{1,200}");
    if (!std::regex_match(id, eventId) || !std::regex_match(session, sessionId)) return {};
    auto type = root["type"].asString();
    auto &payment = obj["payment_status"];
    std::string target;
    if (type == "checkout.session.completed" && payment == "unpaid")
        target = "PENDING";
    else if ((type == "checkout.session.completed" || type == "checkout.session.async_payment_succeeded")
             && payment == "paid")
        target = "SUCCEEDED";
    else if (type == "checkout.session.async_payment_failed" && payment == "unpaid")
        target = "FAILED";
    else return {};
    return StripeEvent{id, session, target, obj["amount_total"].asInt()};
}

Delivery applyEvent(pqxx::connection &db, const StripeEvent &event) {
    pqxx::work tx(db);
    auto match = tx.exec_params("SELECT user_id,id FROM topups WHERE provider_session_id=$1", event.session);
    if (match.empty()) return Delivery::Unlinked;
    auto user = match[0]["user_id"].as<std::int64_t>();
    auto id = match[0]["id"].as<std::string>();
    tx.exec_params1("SELECT user_id FROM wallets WHERE user_id=$1 FOR UPDATE", user);
    auto rows = tx.exec_params("SELECT amount_cents,status FROM topups "
                               "WHERE user_id=$1 AND id=$2 AND provider_session_id=$3 FOR UPDATE",
                               user, id, event.session);
    if (rows.empty()) return Delivery::Unlinked;
    auto amount = rows[0]["amount_cents"].as<std::int64_t>();
    if (amount != event.amount) return Delivery::Mismatch;
    auto status = rows[0]["status"].as<std::string>();
    auto inserted = tx.exec_params(
        "INSERT INTO webhook_events(provider_event_id,provider_session_id,processed_status) "
        "VALUES ($1,$2,$3) ON CONFLICT DO NOTHING RETURNING provider_event_id",
        event.id, event.session, event.target);
    if (inserted.empty()) {
        auto same = tx.exec_params("SELECT 1 FROM webhook_events WHERE provider_event_id=$1 "
                                   "AND provider_session_id=$2 AND processed_status=$3",
                                   event.id, event.session, event.target);
        if (same.empty()) return Delivery::EventCollision;
    }
    bool conflict = status != "PENDING" && event.target != "PENDING" && status != event.target;
    if (!inserted.empty() && status == "PENDING" && event.target != "PENDING") {
        tx.exec_params1("UPDATE topups SET status=$2 WHERE id=$1 RETURNING id", id, event.target);
        if (event.target == "SUCCEEDED") {
            tx.exec_params1("INSERT INTO ledger_entries(user_id,kind,delta_cents,topup_id) "
                            "VALUES ($1,'TOPUP',$2,$3) RETURNING id", user, amount, id);
            tx.exec_params1("UPDATE wallets SET balance_cents=balance_cents+$2 WHERE user_id=$1 RETURNING user_id",
                            user, amount);
        }
    }
    tx.commit();
    return conflict ? Delivery::Conflict : Delivery::Accepted;
}
}

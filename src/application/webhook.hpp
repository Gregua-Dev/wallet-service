#pragma once

#include <pqxx/pqxx>
#include <optional>
#include <string>

namespace wallet {
struct StripeEvent {
    std::string id;
    std::string session;
    std::string target;
    int amount;
};

bool verifySignature(std::string_view header, std::string_view body, const std::string &secret);
std::optional<StripeEvent> parseEvent(std::string_view body);
enum class Delivery { Accepted, Unlinked, Mismatch, Conflict, EventCollision };
Delivery applyEvent(pqxx::connection &db, const StripeEvent &event);
}

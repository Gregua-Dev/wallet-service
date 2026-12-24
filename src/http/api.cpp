#include "api.hpp"
#include "application/services.hpp"
#include <drogon/HttpAppFramework.h>
#include <charconv>
#include <cstdlib>

namespace {
using namespace drogon;
using namespace wallet;
using Reply = std::function<void(const HttpResponsePtr &)>;

struct Sessions {
    std::string first;
    std::string second;

    std::optional<UserId> identify(const HttpRequestPtr &request) const {
        const auto &auth = request->getHeader("authorization");
        if (!first.empty() && auth == "Bearer " + first) {
            return 1;
        }
        if (!second.empty() && auth == "Bearer " + second) {
            return 2;
        }
        return std::nullopt;
    }
};

std::string variable(const char *name) {
    auto value = std::getenv(name);
    return value ? value : "";
}

HttpResponsePtr json(HttpStatusCode status, std::string body) {
    auto response = HttpResponse::newHttpResponse();
    response->setStatusCode(status);
    response->setContentTypeCode(CT_APPLICATION_JSON);
    response->addHeader("Cache-Control", "no-store");
    response->setBody(std::move(body));
    return response;
}

HttpResponsePtr error(HttpStatusCode status, const char *code) {
    Json::Value body;
    body["code"] = code;
    auto response = HttpResponse::newHttpJsonResponse(body);
    response->setStatusCode(status);
    response->addHeader("Cache-Control", "no-store");
    return response;
}

template<class Operation>
void dispatch(ApiWorkers &workers, const Sessions &sessions, const HttpRequestPtr &request,
              Reply reply, Operation operation) {
    const auto user = sessions.identify(request);
    if (!user) {
        reply(error(k401Unauthorized, "UNAUTHORIZED"));
        return;
    }
    if (!workers.slots.try_acquire()) {
        reply(error(k503ServiceUnavailable, "DB_BUSY"));
        return;
    }
    workers.queue.runTaskInQueue([&workers, user = *user, reply = std::move(reply), operation] {
        HttpResponsePtr response;
        try {
            pqxx::connection db{"connect_timeout=2 options='-c statement_timeout=5000'"};
            response = operation(db, user);
        } catch (const pqxx::in_doubt_error &) {
            response = error(k503ServiceUnavailable, "COMMIT_UNKNOWN_RECHECK_WALLET");
        } catch (const pqxx::broken_connection &) {
            response = error(k503ServiceUnavailable, "DB_UNAVAILABLE_RECHECK_WALLET");
        } catch (const pqxx::unique_violation &) {
            response = error(k409Conflict, "LEDGER_CONFLICT_RECHECK_WALLET");
        } catch (const std::overflow_error &) {
            response = error(k409Conflict, "BALANCE_OVERFLOW");
        } catch (const std::exception &) {
            response = error(k500InternalServerError, "OPERATION_FAILED");
        }
        workers.slots.release();
        reply(response);
    });
}

void registerAction(ApiWorkers &workers, const Sessions &sessions, Action action,
                    const std::string &path) {
    drogon::app().registerHandler(path,
        [&workers, sessions, action](const HttpRequestPtr &request, Reply &&reply,
                                    std::string rawId) {
            std::int64_t id{};
            const auto end = rawId.data() + rawId.size();
            auto parsed = std::from_chars(rawId.data(), end, id);
            if (parsed.ec != std::errc{} || parsed.ptr != end) {
                reply(error(k400BadRequest, "INVALID_ORDER_ID"));
                return;
            }
            dispatch(workers, sessions, request, std::move(reply),
                [id, action](pqxx::connection &db, UserId user) {
                    auto result = OrderService::execute(db, user, OrderId{id}, action);
                    if (!result) {
                        return error(k404NotFound, "ORDER_NOT_FOUND");
                    }
                    Json::Value body;
                    body["code"] = result->code;
                    body["status"] = result->status;
                    body["order_id"] = Json::Int64(id);
                    body["balance_cents"] = Json::Int64(result->balance.cents());
                    auto response = HttpResponse::newHttpJsonResponse(body);
                    response->setStatusCode(result->conflict ? k409Conflict : k200OK);
                    response->addHeader("Cache-Control", "no-store");
                    return response;
                });
        }, {Post});
}
} // namespace

void registerApi(ApiWorkers &workers) {
    Sessions sessions{variable("DEMO_TOKEN_1"), variable("DEMO_TOKEN_2")};
    if (!sessions.first.empty() && sessions.first == sessions.second) {
        throw std::invalid_argument("demo tokens must differ");
    }
    drogon::app().registerHandler("/api/wallet",
        [&workers, sessions](const HttpRequestPtr &request, Reply &&reply) {
            dispatch(workers, sessions, request, std::move(reply),
                [](pqxx::connection &db, UserId user) {
                    auto snapshot = WalletService::snapshot(db, user);
                    return snapshot ? json(k200OK, std::move(*snapshot))
                                    : error(k404NotFound, "WALLET_NOT_FOUND");
                });
        }, {Get});
    registerAction(workers, sessions, Action::Pay, "/api/orders/{1}/pay");
    registerAction(workers, sessions, Action::Cancel, "/api/orders/{1}/cancel");
}

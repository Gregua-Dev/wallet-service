#include "api.hpp"
#include "application/webhook.hpp"
#include "application/services.hpp"
#include <drogon/HttpAppFramework.h>
#include <charconv>
#include <regex>
#include <drogon/HttpClient.h>
#include <cstdlib>
#include <optional>
#include <poll.h>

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

// One cache per queue thread, shared by every operation type on that thread.
// Transactions are scoped to a single operation and never leave the worker.
thread_local std::optional<pqxx::connection> workerDb;

pqxx::connection &workerConnection() {
    if (workerDb && workerDb->is_open()) {
        // A server shutdown can leave a FIN or FATAL pending on an idle socket.
        // We don't use LISTEN, so discard unsolicited input before starting work.
        pollfd socket{workerDb->sock(), POLLIN, 0};
        if (socket.fd >= 0 && ::poll(&socket, 1, 0) == 0) {
            return *workerDb;
        }
    }
    return workerDb.emplace("application_name=wallet-worker connect_timeout=2 options='-c statement_timeout=5000'");
}

template<class Operation>
void databaseTask(ApiWorkers &workers, Reply reply, Operation operation) {
    if (!workers.slots.try_acquire()) {
        reply(error(k503ServiceUnavailable, "DB_BUSY"));
        return;
    }
    workers.queue.runTaskInQueue([&workers, reply = std::move(reply), operation] {
        HttpResponsePtr response;
        try {
            // Never replay the operation: a disconnect may follow a committed write.
            response = operation(workerConnection());
        } catch (const pqxx::in_doubt_error &) {
            workerDb.reset();
            response = error(k503ServiceUnavailable, "COMMIT_UNKNOWN_RECHECK_WALLET");
        } catch (const pqxx::broken_connection &) {
            workerDb.reset();
            response = error(k503ServiceUnavailable, "DB_UNAVAILABLE_RECHECK_WALLET");
        } catch (const pqxx::unique_violation &) {
            response = error(k409Conflict, "LEDGER_CONFLICT_RECHECK_WALLET");
        } catch (const std::overflow_error &) {
            response = error(k409Conflict, "BALANCE_OVERFLOW");
        } catch (const std::exception &) {
            workerDb.reset();
            response = error(k500InternalServerError, "OPERATION_FAILED");
        }
        workers.slots.release();
        reply(response);
    });
}

template<class Operation>
void dispatch(ApiWorkers &workers, const Sessions &sessions, const HttpRequestPtr &request,
              Reply reply, Operation operation) {
    const auto user = sessions.identify(request);
    if (!user) {
        reply(error(k401Unauthorized, "UNAUTHORIZED"));
        return;
    }
    databaseTask(workers, std::move(reply), [operation, user = *user](pqxx::connection &db) {
        return operation(db, user);
    });
}

void registerWebhook(ApiWorkers &workers) {
    app().registerHandler("/api/webhooks/stripe",
        [&workers, secret = variable("WEBHOOK_SECRET")](const HttpRequestPtr &request, Reply &&reply) {
            auto body = request->body();
            if (!verifySignature(request->getHeader("stripe-signature"), body, secret)) {
                return reply(error(k400BadRequest, "INVALID_SIGNATURE"));
            }
            auto event = parseEvent(body);
            if (!event) return reply(error(k400BadRequest, "INVALID_EVENT"));
            databaseTask(workers, std::move(reply), [event = *event](pqxx::connection &db) {
                switch (applyEvent(db, event)) {
                case Delivery::Unlinked: return error(k503ServiceUnavailable, "SESSION_NOT_LINKED");
                case Delivery::Mismatch: return error(k400BadRequest, "AMOUNT_MISMATCH");
                case Delivery::EventCollision: return error(k409Conflict, "EVENT_ID_CONFLICT");
                case Delivery::Conflict:
                    LOG_WARN << "Contradictory terminal event " << event.id << " session " << event.session;
                    return json(k200OK, R"({"code":"TERMINAL_CONFLICT"})");
                case Delivery::Accepted: return json(k200OK, R"({"code":"ACCEPTED"})");
                }
                throw std::logic_error("unknown delivery result");
            });
        }, {Post});
}

struct Checkout {
    std::string id;
    int amount;
};

using GatewayReply = std::function<void(std::string, std::string)>;

void createSession(const Checkout &checkout, GatewayReply done) {
    auto publicUrl = variable("MOCK_PUBLIC_URL");
    while (publicUrl.ends_with('/')) publicUrl.pop_back();
    auto client = HttpClient::newHttpClient(variable("CHECKOUT_HOST"));
    Json::Value params;
    params["amount_total"] = checkout.amount;
    params["currency"] = "usd";
    auto request = HttpRequest::newHttpJsonRequest(params);
    request->setMethod(Post);
    request->setPath("/v1/checkout/sessions");
    request->addHeader("Idempotency-Key", checkout.id);
    client->sendRequest(request, [client, checkout, done, publicUrl](ReqResult result, const HttpResponsePtr &response) {
        if (result == ReqResult::Ok && response->statusCode() == k200OK) {
            auto data = response->getJsonObject();
            if (data && (*data)["amount_total"] == checkout.amount && (*data)["currency"] == "usd"
                && (*data)["id"].isString() && (*data)["url"].isString()
                && (*data)["id"].asString().starts_with("cs_")
                && (publicUrl.starts_with("http://") || publicUrl.starts_with("https://"))
                && (*data)["url"].asString() == publicUrl + "/checkout/" + (*data)["id"].asString()) {
                done((*data)["id"].asString(), (*data)["url"].asString());
                return;
            }
        }
        done({}, {});
    }, 5.0);
}

HttpResponsePtr topupResponse(const pqxx::row &row) {
    Json::Value body;
    for (auto name : {"id", "status", "currency", "provider_session_id", "checkout_url", "created_at"}) {
        if (!row[name].is_null()) {
            body[name] = row[name].as<std::string>();
        }
    }
    body["amount_cents"] = row["amount_cents"].as<int>();
    auto response = HttpResponse::newHttpJsonResponse(body);
    response->addHeader("Cache-Control", "no-store");
    return response;
}

void registerTopups(ApiWorkers &workers, Sessions sessions) {
    app().registerHandler("/api/topups/{1}",
        [&workers, sessions](const HttpRequestPtr &request, Reply &&reply, std::string id) {
            if (!std::regex_match(id, std::regex("[a-fA-F0-9]{8}(-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"))) {
                return reply(error(k400BadRequest, "INVALID_TOPUP_ID"));
            }
            dispatch(workers, sessions, request, std::move(reply), [id](pqxx::connection &db, UserId user) {
                pqxx::read_transaction tx(db);
                auto rows = tx.exec_params("SELECT * FROM topups WHERE user_id=$1 AND id=$2", user, id);
                return rows.empty() ? error(k404NotFound, "TOPUP_NOT_FOUND") : topupResponse(rows[0]);
            });
        }, {Get});

    app().registerHandler("/api/topups",
        [&workers, sessions](const HttpRequestPtr &request, Reply &&reply) {
            auto key = request->getHeader("idempotency-key");
            auto data = request->getJsonObject();
            if (key.empty() || key.size() > 255 || key.find_first_not_of(" ") == std::string::npos
                || !data || !data->isObject() || (*data)["amount_cents"].type() != Json::intValue
                || !(*data)["amount_cents"].isInt()) {
                return reply(error(k400BadRequest, "INVALID_TOPUP"));
            }
            int amount = (*data)["amount_cents"].asInt();
            if (amount < 1 || amount > 10000000) {
                return reply(error(k400BadRequest, "INVALID_AMOUNT"));
            }
            auto checkout = std::make_shared<Checkout>(Checkout{"", amount});
            Reply afterCommit = [&workers, sessions, request, reply, checkout](const HttpResponsePtr &response) {
                if (checkout->id.empty()) {
                    return reply(response);
                }
                createSession(*checkout, [&workers, sessions, request, reply, checkout](std::string sid, std::string url) {
                    if (sid.empty()) {
                        return reply(error(k502BadGateway, "RETRY_WITH_SAME_KEY"));
                    }
                    dispatch(workers, sessions, request, reply, [checkout, sid, url](pqxx::connection &db, UserId user) {
                        pqxx::work tx(db);
                        auto rows = tx.exec_params(
                            "UPDATE topups SET provider_session_id=$3,checkout_url=$4 "
                            "WHERE user_id=$1 AND id=$2 AND (provider_session_id IS NULL OR provider_session_id=$3) "
                            "RETURNING *", user, checkout->id, sid, url);
                        tx.commit();
                        return rows.empty() ? error(k409Conflict, "SESSION_CONFLICT") : topupResponse(rows[0]);
                    });
                });
            };
            dispatch(workers, sessions, request, std::move(afterCommit),
                [checkout, key, amount](pqxx::connection &db, UserId user) {
                    pqxx::work tx(db);
                    tx.exec_params("INSERT INTO topups(user_id,request_key,amount_cents) "
                                   "SELECT user_id,$2,$3 FROM wallets WHERE user_id=$1 "
                                   "ON CONFLICT (user_id,request_key) DO NOTHING", user, key, amount);
                    auto rows = tx.exec_params("SELECT * FROM topups WHERE user_id=$1 AND request_key=$2", user, key);
                    tx.commit();
                    if (rows.empty()) return error(k404NotFound, "WALLET_NOT_FOUND");
                    auto row = rows[0];
                    if (row["amount_cents"].as<int>() != amount) {
                        return error(k409Conflict, "AMOUNT_CONFLICT");
                    }
                    if (row["checkout_url"].is_null() && row["status"].as<std::string>() == "PENDING") {
                        checkout->id = row["id"].as<std::string>();
                    }
                    return topupResponse(row);
                });
        }, {Post});
}

void registerOrderCreation(ApiWorkers &workers, Sessions sessions) {
    drogon::app().registerHandler("/api/orders",
        [&workers, sessions](const HttpRequestPtr &request, Reply &&reply) {
            auto body = request->getJsonObject();
            auto key = request->getHeader("idempotency-key");
            if (!body || !body->isObject() || body->size() != 1 || !(*body)["product_id"].isString()
                || key.size() > 255) {
                return reply(error(k400BadRequest, "INVALID_ORDER"));
            }
            const auto product = (*body)["product_id"].asString();
            int price;
            if (product == "standard") price = 8000;
            else if (product == "mini") price = 2000;
            else return reply(error(k400BadRequest, "UNKNOWN_PRODUCT"));

            dispatch(workers, sessions, request, std::move(reply),
                [price, key](pqxx::connection &db, UserId user) {
                    pqxx::work tx(db);
                    auto rows = tx.exec_params(
                        "INSERT INTO orders(user_id,amount_cents,request_key) "
                        "SELECT user_id,$2,NULLIF($3,'') FROM wallets WHERE user_id=$1 "
                        "ON CONFLICT (user_id,request_key) DO NOTHING RETURNING *", user, price, key);
                    const bool created = !rows.empty();
                    if (!created) {
                        rows = tx.exec_params("SELECT * FROM orders WHERE user_id=$1 AND request_key=$2",
                                              user, key);
                    }
                    if (rows.empty()) return error(k404NotFound, "WALLET_NOT_FOUND");
                    auto row = rows[0];
                    if (row["amount_cents"].as<int>() != price) {
                        return error(k409Conflict, "PRODUCT_CONFLICT");
                    }
                    Json::Value result;
                    result["id"] = Json::Int64(row["id"].as<std::int64_t>());
                    result["amount_cents"] = price;
                    result["status"] = row["status"].as<std::string>();
                    tx.commit();
                    auto response = HttpResponse::newHttpJsonResponse(result);
                    response->setStatusCode(created ? k201Created : k200OK);
                    response->addHeader("Cache-Control", "no-store");
                    return response;
                });
        }, {Post});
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
    registerWebhook(workers);
    Sessions sessions{variable("DEMO_TOKEN_1"), variable("DEMO_TOKEN_2")};
    if (!sessions.first.empty() && sessions.first == sessions.second) {
        throw std::invalid_argument("demo tokens must differ");
    }
    drogon::app().registerHandler("/api/wallet",
        [&workers, sessions](const HttpRequestPtr &request, Reply &&reply) {
            dispatch(workers, sessions, request, std::move(reply),
                [exactMoney = request->getParameter("money") == "string",
                 stringIds = request->getParameter("ids") == "string"](pqxx::connection &db, UserId user) {
                    auto snapshot = WalletService::snapshot(db, user, exactMoney, stringIds);
                    return snapshot ? json(k200OK, std::move(*snapshot))
                                    : error(k404NotFound, "WALLET_NOT_FOUND");
                });
        }, {Get});
    registerTopups(workers, sessions);
    registerOrderCreation(workers, sessions);
    registerAction(workers, sessions, Action::Pay, "/api/orders/{1}/pay");
    registerAction(workers, sessions, Action::Cancel, "/api/orders/{1}/cancel");
}

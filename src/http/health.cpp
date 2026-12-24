#include "health.hpp"
#include "persistence/db_probe.hpp"
#include <drogon/HttpAppFramework.h>

using Reply = std::function<void(const drogon::HttpResponsePtr &)>;

static void respond(const Reply &reply, bool healthy) {
    auto response = drogon::HttpResponse::newHttpResponse();
    response->setStatusCode(healthy ? drogon::k200OK : drogon::k503ServiceUnavailable);
    response->setContentTypeCode(drogon::CT_TEXT_PLAIN);
    response->setBody(healthy ? "ok\n" : "unavailable\n");
    reply(response);
}

void registerHealth(DbProbe &probe) {
    drogon::app().registerHandler("/health/live",
        [](const drogon::HttpRequestPtr &, Reply &&reply) {
            respond(reply, true);
        }, {drogon::Get});

    drogon::app().registerHandler("/health/ready",
        [&probe](const drogon::HttpRequestPtr &, Reply &&reply) {
            auto complete = [reply = std::move(reply)](bool ok) {
                respond(reply, ok);
            };
            if (!probe.submit(complete)) {
                complete(false);
            }
        }, {drogon::Get});
}

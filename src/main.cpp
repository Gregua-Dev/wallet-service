#include "http/health.hpp"
#include "http/api.hpp"
#include "persistence/db_probe.hpp"
#include <drogon/HttpAppFramework.h>

int main() {
    DbProbe probe;
    ApiWorkers workers;
    registerApi(workers);
    registerHealth(probe);
    drogon::app()
        .setUploadPath("/tmp/wallet-uploads")
        .addListener("0.0.0.0", 8080)
        .run();
}

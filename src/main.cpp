#include "http/health.hpp"
#include "persistence/db_probe.hpp"
#include <drogon/HttpAppFramework.h>

int main() {
    DbProbe probe;
    registerHealth(probe);
    drogon::app()
        .setUploadPath("/tmp/wallet-uploads")
        .addListener("0.0.0.0", 8080)
        .run();
}

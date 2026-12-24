#pragma once

#include <semaphore>
#include <trantor/utils/ConcurrentTaskQueue.h>

struct ApiWorkers {
    std::counting_semaphore<32> slots{32};
    trantor::ConcurrentTaskQueue queue{4, "wallet-db"};
};

void registerApi(ApiWorkers &workers);
